// One listening session, in two halves. On the main isolate, where Bluetooth lives, [streamFromMic] keeps the mic
// connected until the person taps stop: a dropped link or a restarting mic only means connecting again. Its audio
// packets go to [runSpeechWorker] in a background isolate, which decodes them, feeds the speech pipeline and sends
// captions and levels back to the screen.
import 'dart:async';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:sherpa_onnx/sherpa_onnx.dart' as sherpa;

import 'device.dart';
import 'speech_pipeline.dart';

enum MicStage { connecting, listening, reconnecting, stopped, failed }

typedef MicState = ({MicStage stage, String detail});
typedef MicLevel = ({double level, bool speaking});
typedef WorkerSettings = ({SendPort events, String models, String? asr, Map<String, String>? detect});

/// Sent to the worker when the connection drops, so it closes the line that was being spoken.
const connectionLost = false;

/// A problem that trying again won't fix.
class MicFatal implements Exception {
  MicFatal(this.message);
  final String message;
}

// ---- IMA ADPCM, mirroring the firmware's encoder ----
const _steps = [
  7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, //
  157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552,
  1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487,
  12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
];
const _indexStep = [-1, -1, -1, -1, 2, 4, 6, 8];

/// One notification: seq, step index, predictor (int16 little-endian), then 256 four-bit codes, low nibble first.
/// Each packet carries the decoder state it starts from, so a lost one never garbles the next. Returns null for a
/// packet that isn't one.
Float32List? decodePacket(Uint8List packet) {
  if (packet.length != packetBytes || packet[1] > 88) return null;
  var index = packet[1];
  var predictor = ByteData.sublistView(packet).getInt16(2, Endian.little);
  final out = Float32List((packetBytes - 4) * 2);
  for (var i = 0; i < out.length; i++) {
    final code = packet[4 + (i >> 1)] >> ((i & 1) * 4) & 15;
    final step = _steps[index];
    var delta = step >> 3;
    if (code & 4 != 0) delta += step;
    if (code & 2 != 0) delta += step >> 1;
    if (code & 1 != 0) delta += step >> 2;
    predictor = (code & 8 != 0 ? predictor - delta : predictor + delta).clamp(-32768, 32767);
    index = (index + _indexStep[code & 7]).clamp(0, 88);
    out[i] = predictor / 32768.0;
  }
  return out;
}

/// Main isolate: connects to [mic], sends its packets to [worker] and reports stages, reconnecting until [stop]
/// completes. Throws [MicFatal] when the mic no longer knows this phone.
Future<void> streamFromMic(MicLink link, SavedMic mic, {required SendPort worker, required Future<void> stop, required void Function(MicState) onState}) async {
  var stopped = false;
  stop.whenComplete(() => stopped = true);
  for (var attempt = 0; !stopped; attempt++) {
    if (attempt > 0) {
      // Back off a little, but wake at once for stop.
      await Future.any([Future<void>.delayed(Duration(seconds: math.min(attempt, 3))), stop]);
      if (stopped) break;
    }
    onState((stage: attempt == 0 ? MicStage.connecting : MicStage.reconnecting, detail: ''));
    var why = 'The mic disconnected. Reconnecting.';
    MicFatal? fatal;
    var heard = false;
    final ended = Completer<void>();
    // No audio for 5 s means the link is dead even if Bluetooth hasn't noticed yet.
    final packets = link.listen(mic).timeout(const Duration(seconds: 5)).listen(
      (packet) {
        if (!heard) {
          heard = true;
          attempt = 0;
          onState((stage: MicStage.listening, detail: ''));
        }
        worker.send(packet);
      },
      onError: (Object error) {
        switch (error) {
          case SetupFailure(code: 'unlinked'):
            fatal = MicFatal('${mic.name} was reset or linked to another phone. Forget it in settings, then set it up again.');
          case SetupFailure(code: 'bluetooth_off'):
            why = "Bluetooth is off. Turn it on and listening carries on.";
          case TimeoutException() when heard:
            why = 'The mic stopped sending. Reconnecting.';
          default:
            why = "Can't reach ${mic.name}. Check it's powered and nearby.";
        }
        if (!ended.isCompleted) ended.complete();
      },
      onDone: () {
        if (!ended.isCompleted) ended.complete();
      },
      cancelOnError: true,
    );
    await Future.any([ended.future, stop]);
    await packets.cancel();
    if (heard) worker.send(connectionLost);
    if (fatal case final fatal?) throw fatal;
    if (!stopped) onState((stage: MicStage.reconnecting, detail: why));
  }
}

/// Background isolate: decodes packets, runs the speech pipeline and sends captions, levels and, at the end, a
/// stopped or failed [MicState]. Sends its own [SendPort] first; send it packets, [connectionLost], or null to stop.
Future<void> runSpeechWorker(WorkerSettings settings) async {
  final events = settings.events;
  final inbox = ReceivePort();
  SpeechPipeline? pipeline;
  var failure = '', stopped = false;
  events.send(inbox.sendPort);
  try {
    sherpa.initBindings();
    pipeline = SpeechPipeline(settings.models, events.send, asrDirectory: settings.asr, detect: settings.detect, onDetected: events.send);
    var frame = Float32List(frameSamples);
    var filled = 0, energy = 0.0, wasSpeaking = false;
    final meter = Stopwatch()..start();
    await for (final message in inbox) {
      if (message == null) {
        stopped = true;
        break;
      }
      if (message == connectionLost) {
        pipeline.finish(); // Closes the line that was being spoken when the connection ended.
        filled = 0;
        energy = 0;
        events.send((level: 0.0, speaking: false));
        continue;
      }
      final samples = decodePacket(message as Uint8List) ?? (throw MicFatal('The mic sent audio this app does not understand. Update its firmware.'));
      for (final sample in samples) {
        frame[filled++] = sample;
        energy += sample * sample;
        if (filled < frameSamples) continue;
        pipeline.accept(frame);
        final speaking = pipeline.speaking;
        if (speaking != wasSpeaking || meter.elapsedMilliseconds >= 60) {
          // Roughly -60 dBFS to 0 dBFS, mapped onto 0 to 1.
          final rms = math.sqrt(energy / frameSamples);
          events.send((level: (1 + math.log(math.max(rms, .001)) / math.ln10 / 3).clamp(0.0, 1.0), speaking: speaking));
          wasSpeaking = speaking;
          meter.reset();
        }
        frame = Float32List(frameSamples);
        filled = 0;
        energy = 0;
      }
    }
  } on MicFatal catch (e) {
    failure = e.message;
  } catch (error) {
    failure = 'Listening stopped: $error';
  } finally {
    try {
      pipeline?.finish();
    } finally {
      pipeline?.dispose();
      inbox.close();
      events.send((stage: stopped ? MicStage.stopped : MicStage.failed, detail: failure));
    }
  }
}
