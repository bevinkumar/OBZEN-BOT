// Feeds recorded speech through the real speech pipeline, in the mic's 32 ms frames, on a Windows computer.
//   flutter test --dart-define=CLIPS=<folder of 16 kHz mono wavs with trans.txt>
// Needs the models from download_models.py. Without CLIPS only the text tidying is checked.
import 'dart:ffi';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:obzen_listen/speech_pipeline.dart';
import 'package:sherpa_onnx/sherpa_onnx.dart' as sherpa;

const _clips = String.fromEnvironment('CLIPS');

Float32List _wav(File file) {
  final bytes = file.readAsBytesSync();
  final data = ByteData.sublistView(bytes);
  var at = 12;
  while (String.fromCharCodes(bytes.sublist(at, at + 4)) != 'data') {
    at += 8 + data.getUint32(at + 4, Endian.little);
  }
  final count = data.getUint32(at + 4, Endian.little) ~/ 2;
  return Float32List.fromList([for (var i = 0; i < count; i++) data.getInt16(at + 8 + i * 2, Endian.little) / 32768]);
}

List<String> _transcribe(List<Float32List> clips, double gain) {
  final lines = <String>[];
  final pipeline = SpeechPipeline('assets/models', (c) {
    if (c.isFinal && c.text.isNotEmpty) lines.add(c.text);
  });
  final random = Random(1);
  // Room hiss at roughly what the INMP441 reads in a quiet room (RMS ~180 of 32768).
  Float32List noisy(Float32List x) => Float32List.fromList([for (final s in x) s * gain + (random.nextDouble() - .5) * .019]);
  final silence = Float32List(sampleRate);
  for (final clip in [silence, for (final c in clips) ...[c, silence]]) {
    final audio = noisy(clip);
    for (var i = 0; i + frameSamples <= audio.length; i += frameSamples) {
      pipeline.accept(Float32List.sublistView(audio, i, i + frameSamples));
    }
  }
  pipeline.finish();
  pipeline.dispose();
  return lines;
}

void main() {
  test('tidy ends lines cleanly', () {
    expect(tidy('hello there,'), 'Hello there.');
    expect(tidy('is it working?'), 'Is it working?');
    expect(tidy(''), '');
  });

  test('long lines split at the last finished sentence', () {
    List<String> w(String s) => s.split(' ');
    expect(sentenceBreak(w('It is noisier. But faster. So we use it every')), 5); // "It is noisier. But faster."
    expect(sentenceBreak(w('One sentence so far, still going on')), 0);
    expect(sentenceBreak(w('Too new to cut. Just')), 0); // Keeps at least 3 words live
  });

  test('speech becomes text, loud and quiet', () {
    final dlls = '${Platform.environment['LOCALAPPDATA']}\\Pub\\Cache\\hosted\\pub.dev\\sherpa_onnx_windows-2.0.4\\windows\\x64';
    DynamicLibrary.open('$dlls\\onnxruntime.dll'); // Before Windows' own, older copy in System32 gets picked
    sherpa.initBindings(dlls);
    final folder = Directory(_clips);
    final names = File('${folder.path}/trans.txt').readAsLinesSync().map((l) => l.split(' ').first).toList();
    final clips = [for (final n in names) _wav(File('${folder.path}/$n'))];
    for (final gain in [1.0, .1]) {
      final lines = _transcribe(clips, gain);
      // ignore: avoid_print
      print('gain $gain:\n  ${lines.join('\n  ')}');
      expect(lines.join(' ').toLowerCase(), allOf(contains('dentist'), contains('friday'), contains('bangalore')));
    }
  }, skip: _clips.isEmpty ? 'Set CLIPS to a folder of speech clips' : false);
}
