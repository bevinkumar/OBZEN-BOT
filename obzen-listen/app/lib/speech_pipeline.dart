// Mic audio in, captions out, all on the phone.
//
//   raw ──► GTCRN denoiser ──► Silero VAD   (decides when a person is speaking)
//    └────────────────────────► streaming recogniser ──► punctuation on finished lines (English only)
//
// English uses the bundled FastConformer; Indian languages use a downloaded Zipformer (see language.dart).
//
// The recogniser hears the raw audio, not the denoised copy: on our tests the denoiser's artefacts raised the word
// error rate from 4.7% to 8.5%, while the recogniser itself copes with room noise. The denoiser still earns its place
// by keeping fans, hums and clatter from opening the VAD, so background noise alone never produces text.
import 'dart:collection';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:sherpa_onnx/sherpa_onnx.dart' as sherpa;
// The package's own getResult drops each token's log-probability, which language detection needs.
// ignore: implementation_imports
import 'package:sherpa_onnx/src/sherpa_onnx_bindings.dart' show SherpaOnnxBindings;
// ignore: implementation_imports
import 'package:sherpa_onnx/src/utils.dart' show toDartString;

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

/// The language auto-detection settled on, by code.
typedef Detected = ({String language});

class SpeechPipeline {
  /// The recogniser is [asrDirectory]'s downloaded language, or the bundled English one without it. With [detect]
  /// (language code to downloaded folder) it first works out which language is spoken and reports it to [onDetected].
  SpeechPipeline(this._models, this.onCaption, {String? asrDirectory, Map<String, String>? detect, this.onDetected}) {
    String path(String name) => '$_models${Platform.pathSeparator}$name';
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
    if (detect != null) {
      _pool = {for (final MapEntry(:key, :value) in detect.entries) key: _recognizerFor(value)};
      _detecting = true;
    } else {
      _use(asrDirectory);
    }
  }

  /// Silero's speech probability needed to open a line. Raise it if background talk from a TV gets transcribed.
  static const vadThreshold = 0.5;

  final String _models;
  final void Function(Caption) onCaption;
  final void Function(Detected)? onDetected;
  sherpa.OnlineRecognizer? _recognizer;
  late final sherpa.VoiceActivityDetector _vad;
  late final sherpa.OnlineSpeechDenoiser _denoiser;
  sherpa.OnlinePunctuation? _punctuation;
  bool _englishActive = false;
  sherpa.OnlinePunctuation? get _punct => _englishActive ? _punctuation : null; // It knows only English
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

  sherpa.OnlineRecognizer _recognizerFor(String directory) {
    String asr(String name) => '$directory${Platform.pathSeparator}$name';
    return sherpa.OnlineRecognizer(
      sherpa.OnlineRecognizerConfig(
        model: sherpa.OnlineModelConfig(
          transducer: sherpa.OnlineTransducerModelConfig(encoder: asr('asr-encoder.int8.onnx'), decoder: asr('asr-decoder.int8.onnx'), joiner: asr('asr-joiner.int8.onnx')),
          tokens: asr('asr-tokens.txt'),
          numThreads: 2,
          debug: false,
        ),
        decodingMethod: 'greedy_search',
        enableEndpoint: false, // The VAD decides where lines end.
      ),
    );
  }

  /// Sets up the recogniser for [directory]'s language, or for English, with punctuation, when it's null.
  void _use(String? directory) {
    _recognizer = _recognizerFor(directory ?? _models);
    _englishActive = directory == null;
    if (_englishActive) _punctuation = _punctuationModel();
  }

  // Other languages' lines end at pauses, unpunctuated.
  sherpa.OnlinePunctuation _punctuationModel() {
    String path(String name) => '$_models${Platform.pathSeparator}$name';
    return sherpa.OnlinePunctuation(
      config: sherpa.OnlinePunctuationConfig(
        model: sherpa.OnlinePunctuationModelConfig(cnnBiLstm: path('punct.int8.onnx'), bpeVocab: path('punct-bpe.vocab'), debug: false),
      ),
    );
  }

  void accept(Float32List raw) {
    final clean = _denoiser.run(samples: raw, sampleRate: sampleRate).samples;
    if (clean.isNotEmpty) _vad.acceptWaveform(clean);
    // The VAD also queues whole segments, which this streaming path doesn't use.
    while (!_vad.isEmpty()) {
      _vad.pop();
    }
    if (_detecting) return _listenForLanguage(raw, speaking);
    _hear(raw, speaking);
  }

  // ---- Language detection ----
  // Each downloaded language's recogniser transcribes the first [detectSeconds] of speech, and the one surest of its
  // words wins, by mean token log-probability. Those models share one training recipe, so their scores compare; the
  // English model's don't, so English is recognised instead by the winner writing mostly Latin letters, as these
  // models do for English words. On FLEURS this chose right 85% of the time across all six languages.
  static const detectSeconds = 8;

  /// Below its figure here, a line's mean token log-probability says it probably isn't in that model's language. Set on
  /// FLEURS so that 0-4% of a model's own whole lines fall below while 90-98% of other languages' do; on 3-second
  /// lines, up to a quarter of its own do, which only costs a re-check.
  static const switchBelow = {'en': -0.327, 'hi': -0.651, 'te': -0.569, 'ta': -0.489, 'kn': -0.534, 'ml': -0.573};

  /// With auto-detect, every language's recogniser by code, all kept loaded so each line's language can be re-checked.
  /// English joins the first time it's chosen.
  Map<String, sherpa.OnlineRecognizer>? _pool;
  bool _detecting = false;
  String _current = ''; // The code of the language in use, with auto-detect
  final _lineAudio = <Float32List>[]; // The line being spoken, kept with auto-detect for a re-check
  final _trials = <String, sherpa.OnlineStream>{};
  // ponytail: everything from the first speech on is held until the language is known; capped at a minute.
  final _held = <(Float32List, bool)>[];
  int _heardSpeech = 0;

  void _listenForLanguage(Float32List raw, bool speech) {
    if (_held.isEmpty) {
      _preRoll.addLast(raw);
      if (_preRoll.length > 16) _preRoll.removeFirst();
      if (!speech) return;
      // Speech began: keep the moments before it too, so the first syllables reach the detector and the transcript.
      for (final frame in _preRoll.take(_preRoll.length - 1)) {
        _held.add((frame, false));
        _try(frame);
      }
      _preRoll.clear();
    }
    _held.add((raw, speech));
    if (speech) {
      _try(raw);
      _heardSpeech += raw.length;
    }
    if (_heardSpeech >= detectSeconds * sampleRate || _held.length * frameSamples >= 60 * sampleRate) _decide();
  }

  void _try(Float32List frame) {
    for (final MapEntry(key: code, value: recognizer) in _pool!.entries) {
      final stream = _trials[code] ??= recognizer.createStream();
      stream.acceptWaveform(samples: frame, sampleRate: sampleRate);
      _decode(recognizer, stream);
    }
  }

  void _decide() {
    _detecting = false;
    var best = '', bestScore = double.negativeInfinity, latin = 0.0;
    for (final MapEntry(key: code, value: stream) in _trials.entries) {
      final result = _fullResult(_pool![code]!, stream);
      final score = _meanProb(result);
      if (score > bestScore) (best, bestScore, latin) = (code, score, latinShare(result['text'] as String? ?? ''));
      stream.free();
    }
    _trials.clear();
    _log('detected ${best.isEmpty || latin > .3 ? 'en' : best} (best $best ${bestScore.toStringAsFixed(3)}, Latin ${latin.toStringAsFixed(2)})');
    _switchTo(best.isEmpty || latin > .3 ? 'en' : best);
    // Now transcribe what was held, exactly as it was heard.
    final held = List.of(_held);
    _held.clear();
    _preRoll.clear();
    for (final (frame, speech) in held) {
      _hear(frame, speech);
    }
  }

  void _switchTo(String code) {
    _recognizer = _pool![code] ??= _recognizerFor(_models); // Only English can be missing
    _current = code;
    _englishActive = code == 'en';
    if (_englishActive) _punctuation ??= _punctuationModel();
    onDetected?.call((language: code));
  }

  /// The line just heard sounded unlike the current language. Each Indian language's recogniser transcribes it again;
  /// the surest wins, or English if the winner wrote mostly Latin letters, as at the start. It switches only if the
  /// new language's model is sure of the line by its own threshold too, so a false alarm doesn't flip the language.
  /// Returns the line in the new language, or null to keep the current one.
  String? _recheck() {
    final clock = Stopwatch()..start();
    var best = '', bestScore = double.negativeInfinity, bestText = '';
    final scores = <String>[];
    for (final MapEntry(key: code, value: recognizer) in _pool!.entries) {
      if (code == 'en') continue;
      final (text, score) = _transcribe(recognizer, _lineAudio);
      scores.add('$code ${score.toStringAsFixed(3)}');
      if (score > bestScore) (best, bestScore, bestText) = (code, score, text);
    }
    _log('recheck ${clock.elapsedMilliseconds} ms: ${scores.join(', ')}; Latin ${latinShare(bestText).toStringAsFixed(2)}');
    if (best.isEmpty) return null;
    if (latinShare(bestText) > .3) {
      if (_current == 'en') return null;
      final (text, score) = _transcribe(_pool!['en'] ??= _recognizerFor(_models), _lineAudio);
      _log('  English ${score.toStringAsFixed(3)} (needs ${switchBelow['en']})');
      if (score < switchBelow['en']!) return null;
      _switchTo('en');
      _log('  switched to en');
      return text;
    }
    if (best == _current || bestScore < switchBelow[best]!) {
      _log('  stays $_current (best $best needs ${switchBelow[best]})');
      return null;
    }
    _switchTo(best);
    _log('  switched to $best');
    return bestText;
  }

  (String, double) _transcribe(sherpa.OnlineRecognizer recognizer, List<Float32List> audio) {
    final stream = recognizer.createStream();
    for (final frame in [...audio, _tail]) {
      stream.acceptWaveform(samples: frame, sampleRate: sampleRate);
    }
    stream.inputFinished();
    _decode(recognizer, stream);
    final result = _fullResult(recognizer, stream);
    stream.free();
    return (result['text'] as String? ?? '', _meanProb(result));
  }

  static double _meanProb(Map<String, dynamic> result) {
    final probs = (result['ys_probs'] as List? ?? const []).cast<num>();
    return probs.isEmpty ? double.negativeInfinity : probs.fold(0.0, (sum, p) => sum + p) / probs.length;
  }

  Map<String, dynamic> _fullResult(sherpa.OnlineRecognizer recognizer, sherpa.OnlineStream stream) {
    final json = SherpaOnnxBindings.getOnlineStreamResultAsJson!(recognizer.ptr, stream.ptr);
    try {
      return jsonDecode(toDartString(json)) as Map<String, dynamic>;
    } finally {
      SherpaOnnxBindings.destroyOnlineStreamResultJson!(json);
    }
  }

  void _hear(Float32List raw, bool speech) {
    var stream = _stream;
    if (stream == null) {
      _preRoll.addLast(raw);
      if (_preRoll.length > 16) _preRoll.removeFirst();
      if (!speech) return;
      stream = _stream = _recognizer!.createStream();
      for (final frame in _preRoll) {
        stream.acceptWaveform(samples: frame, sampleRate: sampleRate);
        _lineSamples += frame.length;
        if (_pool != null) _lineAudio.add(frame);
      }
      _preRoll.clear();
    } else {
      stream.acceptWaveform(samples: raw, sampleRate: sampleRate);
      _lineSamples += raw.length;
      if (_pool != null) _lineAudio.add(raw);
    }

    if (!speech || _lineSamples >= 25 * sampleRate) return _finishLine();
    if (_decode(_recognizer!, stream)) {
      final words = _words(_recognizer!.getResult(stream).text);
      if (_punct != null && words.length - _committed >= longLine) _commitSentences(words);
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
    final punctuated = _words(_punct!.addPunct(live.join(' ')));
    if (punctuated.length != live.length) return; // Can't line them up, so wait for the pause or the 25 s limit
    final cut = sentenceBreak(punctuated);
    if (cut == 0) return;
    onCaption((text: tidy(punctuated.take(cut).join(' ')), isFinal: true));
    _committed += cut;
  }

  bool _decode(sherpa.OnlineRecognizer recognizer, sherpa.OnlineStream stream) {
    var decoded = false;
    while (recognizer.isReady(stream)) {
      recognizer.decode(stream);
      decoded = true;
    }
    return decoded;
  }

  void _finishLine() {
    final stream = _stream;
    if (stream == null) return;
    stream.acceptWaveform(samples: _tail, sampleRate: sampleRate);
    stream.inputFinished();
    _decode(_recognizer!, stream);
    final result = _fullResult(_recognizer!, stream);
    var text = _words(result['text'] as String? ?? '').skip(_committed).join(' ');
    stream.free();
    _stream = null;
    // With auto-detect, a line of 2 s or more that the model wasn't sure of may be a change of language.
    // ponytail: sentences an English line already finished early stay as they were; only the rest is redone.
    if (_pool != null && !_detecting && _lineSamples >= 2 * sampleRate) {
      final score = _meanProb(result);
      _log('line ${(_lineSamples / sampleRate).toStringAsFixed(1)} s in $_current: ${score.toStringAsFixed(3)} (rechecks below ${switchBelow[_current]})');
      if (score < switchBelow[_current]!) text = _recheck() ?? text;
    }
    _lineAudio.clear();
    _partial = '';
    _lineSamples = 0;
    _committed = 0;
    final punct = _punct;
    onCaption((text: text.isEmpty ? '' : punct == null ? text : tidy(punct.addPunct(text)), isFinal: true));
  }

  /// Ends the line being spoken. While still detecting, it settles on a language with whatever speech it has.
  void finish() {
    if (_detecting && _heardSpeech > 0) _decide();
    _finishLine();
  }

  void dispose() {
    _stream?.free();
    for (final stream in _trials.values) {
      stream.free();
    }
    final pool = _pool;
    if (pool != null) {
      for (final recognizer in pool.values) {
        recognizer.free();
      }
    } else {
      _recognizer?.free();
    }
    _punctuation?.free();
    _denoiser.free();
    _vad.free();
  }
}

// ponytail: language decisions go to the log (adb logcat -s flutter) while the thresholds are tuned on real mics.
// ignore: avoid_print
void _log(String message) => print('obzen-lang $message');

/// The share of [text]'s letters that are Latin. Vowel signs and other marks don't count as letters.
double latinShare(String text) {
  final letters = RegExp(r'\p{L}', unicode: true).allMatches(text).length;
  return letters == 0 ? 0 : RegExp('[A-Za-z]').allMatches(text).length / letters;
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
