// Mic audio in, captions out, all on the phone.
//
//   raw ──► GTCRN denoiser ──► Silero VAD   (decides when a person is speaking)
//    └────────────────────────► FastConformer streaming recogniser ──► punctuation on finished lines
//
// The recogniser hears the raw audio, not the denoised copy: on our tests the denoiser's artefacts raised the word
// error rate from 4.7% to 8.5%, while the recogniser itself copes with room noise. The denoiser still earns its place
// by keeping fans, hums and clatter from opening the VAD, so background noise alone never produces text.
import 'dart:collection';
import 'dart:io';
import 'dart:typed_data';

import 'package:sherpa_onnx/sherpa_onnx.dart' as sherpa;

const sampleRate = 16000;
const frameSamples = 512;
const modelFiles = [
  'asr-encoder.int8.onnx',
  'asr-decoder.int8.onnx',
  'asr-joiner.int8.onnx',
  'asr-tokens.txt',
  'punct.int8.onnx',
  'punct-bpe.vocab',
  'silero_vad.onnx',
  'gtcrn_simple.onnx',
];

typedef Caption = ({String text, bool isFinal});

class SpeechPipeline {
  SpeechPipeline(String modelDirectory, this.onCaption) {
    String path(String name) => '$modelDirectory${Platform.pathSeparator}$name';
    _recognizer = sherpa.OnlineRecognizer(
      sherpa.OnlineRecognizerConfig(
        model: sherpa.OnlineModelConfig(
          transducer: sherpa.OnlineTransducerModelConfig(
            encoder: path('asr-encoder.int8.onnx'),
            decoder: path('asr-decoder.int8.onnx'),
            joiner: path('asr-joiner.int8.onnx'),
          ),
          tokens: path('asr-tokens.txt'),
          numThreads: 2,
          debug: false,
        ),
        decodingMethod: 'greedy_search',
        enableEndpoint: false, // The VAD decides where lines end.
      ),
    );
    _vad = sherpa.VoiceActivityDetector(
      config: sherpa.VadModelConfig(
        sileroVad: sherpa.SileroVadModelConfig(
          model: path('silero_vad.onnx'),
          threshold: vadThreshold,
          minSpeechDuration: 0.15,
          minSilenceDuration: 0.5,
          maxSpeechDuration: 30,
        ),
        debug: false,
      ),
      bufferSizeInSeconds: 30,
    );
    _denoiser = sherpa.OnlineSpeechDenoiser(
      sherpa.OnlineSpeechDenoiserConfig(
        model: sherpa.OfflineSpeechDenoiserModelConfig(
          gtcrn: sherpa.OfflineSpeechDenoiserGtcrnModelConfig(model: path('gtcrn_simple.onnx')),
        ),
      ),
    );
    _punctuation = sherpa.OnlinePunctuation(
      config: sherpa.OnlinePunctuationConfig(
        model: sherpa.OnlinePunctuationModelConfig(cnnBiLstm: path('punct.int8.onnx'), bpeVocab: path('punct-bpe.vocab'), debug: false),
      ),
    );
  }

  /// Silero's speech probability needed to open a line. Raise it if background talk from a TV gets transcribed.
  static const vadThreshold = 0.5;

  final void Function(Caption) onCaption;
  late final sherpa.OnlineRecognizer _recognizer;
  late final sherpa.VoiceActivityDetector _vad;
  late final sherpa.OnlineSpeechDenoiser _denoiser;
  late final sherpa.OnlinePunctuation _punctuation;
  // About half a second of raw audio from before the VAD noticed speech, so first syllables aren't lost.
  final _preRoll = Queue<Float32List>();
  final _tail = Float32List(sampleRate ~/ 2);
  sherpa.OnlineStream? _stream;
  String _partial = '';
  int _lineSamples = 0;
  int _committed = 0; // Words of the current stream already sent as finished sentences

  /// Live lines this many words long are split at their last finished sentence, so nonstop speech (a video, a
  /// lecture) becomes sentences instead of one 25-second paragraph.
  static const longLine = 20;

  bool get speaking => _vad.isDetected();

  void accept(Float32List raw) {
    final clean = _denoiser.run(samples: raw, sampleRate: sampleRate).samples;
    if (clean.isNotEmpty) _vad.acceptWaveform(clean);
    // The VAD also queues whole segments, which this streaming path doesn't use.
    while (!_vad.isEmpty()) {
      _vad.pop();
    }
    _hear(raw, speaking);
  }

  void _hear(Float32List raw, bool speech) {
    var stream = _stream;
    if (stream == null) {
      _preRoll.addLast(raw);
      if (_preRoll.length > 16) _preRoll.removeFirst();
      if (!speech) return;
      stream = _stream = _recognizer.createStream();
      for (final frame in _preRoll) {
        stream.acceptWaveform(samples: frame, sampleRate: sampleRate);
        _lineSamples += frame.length;
      }
      _preRoll.clear();
    } else {
      stream.acceptWaveform(samples: raw, sampleRate: sampleRate);
      _lineSamples += raw.length;
    }

    if (!speech || _lineSamples >= 25 * sampleRate) return _finishLine();
    if (_decode(stream)) {
      final words = _words(_recognizer.getResult(stream).text);
      if (words.length - _committed >= longLine) _commitSentences(words);
      final live = words.skip(_committed).join(' ');
      if (live.isNotEmpty && live != _partial) {
        _partial = live;
        onCaption((text: _capitalise(live), isFinal: false));
      }
    }
  }

  // ponytail: words already committed are never revised; the recogniser rarely changes words that far back.
  void _commitSentences(List<String> words) {
    final live = words.skip(_committed).toList();
    final punctuated = _words(_punctuation.addPunct(live.join(' ')));
    if (punctuated.length != live.length) return; // Can't line them up, so wait for the pause or the 25 s limit
    final cut = sentenceBreak(punctuated);
    if (cut == 0) return;
    onCaption((text: tidy(punctuated.take(cut).join(' ')), isFinal: true));
    _committed += cut;
  }

  bool _decode(sherpa.OnlineStream stream) {
    var decoded = false;
    while (_recognizer.isReady(stream)) {
      _recognizer.decode(stream);
      decoded = true;
    }
    return decoded;
  }

  void _finishLine() {
    final stream = _stream;
    if (stream == null) return;
    stream.acceptWaveform(samples: _tail, sampleRate: sampleRate);
    stream.inputFinished();
    _decode(stream);
    final text = _words(_recognizer.getResult(stream).text).skip(_committed).join(' ');
    stream.free();
    _stream = null;
    _partial = '';
    _lineSamples = 0;
    _committed = 0;
    onCaption((text: text.isEmpty ? '' : tidy(_punctuation.addPunct(text)), isFinal: true));
  }

  void finish() => _finishLine();

  void dispose() {
    _stream?.free();
    _punctuation.free();
    _denoiser.free();
    _vad.free();
    _recognizer.free();
  }
}

List<String> _words(String text) => text.trim().split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();

/// How many of [punctuated] words to finish as sentences: up to the last word ending a sentence, as long as at least
/// [keep] words follow it to stay live. 0 if there's no such sentence end yet.
int sentenceBreak(List<String> punctuated, {int keep = 3}) {
  for (var i = punctuated.length - 1 - keep; i >= 0; i--) {
    if (RegExp(r'[.?!]$').hasMatch(punctuated[i])) return i + 1;
  }
  return 0;
}

String _capitalise(String text) => text.isEmpty ? text : text[0].toUpperCase() + text.substring(1);

/// The punctuation model sometimes ends a line on a comma, and leaves a line with none at all.
String tidy(String text) {
  final trimmed = _capitalise(text.trim().replaceFirst(RegExp(r'[,;:]+$'), ''));
  if (trimmed.isEmpty || RegExp(r'[.?!]$').hasMatch(trimmed)) return trimmed;
  return '$trimmed.';
}
