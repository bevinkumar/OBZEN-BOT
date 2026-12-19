// Feeds recorded speech through the real speech pipeline, in the mic's 32 ms frames, on a Windows computer.
//   flutter test --dart-define=CLIPS=<folder of 16 kHz mono wavs with trans.txt>
// Needs the models from download_models.py. Without CLIPS only the text tidying is checked.
// For an Indian language, also give a folder holding its downloaded model, and FLEURS clips listed in trans.tsv:
//   flutter test --dart-define=ASR=<folder with asr-encoder.int8.onnx etc> --dart-define=CLIPS=<folder with trans.tsv>
// Auto-detection takes a folder holding app-<code> model folders and <code> FLEURS clip folders for en and the rest:
//   flutter test --dart-define=DETECT=<folder>
import 'dart:ffi';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:obzen_listen/speech_pipeline.dart';
import 'package:sherpa_onnx/sherpa_onnx.dart' as sherpa;

const _clips = String.fromEnvironment('CLIPS');
const _asr = String.fromEnvironment('ASR');
const _detect = String.fromEnvironment('DETECT');

Float32List _wav(File file) {
  final bytes = file.readAsBytesSync();
  final data = ByteData.sublistView(bytes);
  var at = 12;
  while (String.fromCharCodes(bytes.sublist(at, at + 4)) != 'data') {
    at += 8 + data.getUint32(at + 4, Endian.little);
  }
  if (data.getUint16(34, Endian.little) == 32) {
    // 32-bit float, as FLEURS clips come
    return Float32List.fromList([for (var i = 0; i < data.getUint32(at + 4, Endian.little) ~/ 4; i++) data.getFloat32(at + 8 + i * 4, Endian.little)]);
  }
  final count = data.getUint32(at + 4, Endian.little) ~/ 2;
  return Float32List.fromList([for (var i = 0; i < count; i++) data.getInt16(at + 8 + i * 2, Endian.little) / 32768]);
}

List<String> _transcribe(List<Float32List> clips, double gain) {
  final lines = <String>[];
  final pipeline = SpeechPipeline('assets/models', (c) {
    if (c.isFinal && c.text.isNotEmpty) lines.add(c.text);
  }, asrDirectory: _asr.isEmpty ? null : _asr);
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

  test('latinShare counts letters, not vowel signs', () {
    expect(latinShare('gap year'), 1);
    expect(latinShare('కోర్సులో'), 0);
    expect(latinShare('ఒక gap'), closeTo(3 / 5, .01)); // ఒ and క, then Latin g, a, p
    expect(latinShare(''), 0);
  });

  test('long lines split at the last finished sentence', () {
    List<String> w(String s) => s.split(' ');
    expect(sentenceBreak(w('It is noisier. But faster. So we use it every')), 5); // "It is noisier. But faster."
    expect(sentenceBreak(w('One sentence so far, still going on')), 0);
    expect(sentenceBreak(w('Too new to cut. Just')), 0); // Keeps at least 3 words live
  });

  test('speech becomes text, loud and quiet', () {
    _loadSherpa();
    final folder = Directory(_clips);
    final names = File('${folder.path}/trans.txt').readAsLinesSync().map((l) => l.split(' ').first).toList();
    final clips = [for (final n in names) _wav(File('${folder.path}/$n'))];
    for (final gain in [1.0, .1]) {
      final lines = _transcribe(clips, gain);
      // ignore: avoid_print
      print('gain $gain:\n  ${lines.join('\n  ')}');
      expect(lines.join(' ').toLowerCase(), allOf(contains('dentist'), contains('friday'), contains('bangalore')));
    }
  }, skip: _clips.isEmpty || _asr.isNotEmpty ? 'Set CLIPS to a folder of speech clips' : false);

  test('an Indian language becomes text', () {
    _loadSherpa();
    final rows = File('$_clips/trans.tsv').readAsLinesSync().take(6).map((l) => l.split('\t')).toList();
    // FLEURS volumes vary by 40 dB, so bring each clip to a speaking level, as MIC_SHIFT does for the real mic.
    final lines = _transcribe([for (final r in rows) _level(_wav(File('$_clips/${r[0]}')))], 1);
    // ignore: avoid_print
    print(lines.join('\n'));
    // Character error rate over everything, ignoring spaces and punctuation: about 15-23% on a PC with these models.
    String letters(String s) => s.toLowerCase().replaceAll(RegExp(r'[\s\p{P}]', unicode: true), '');
    final reference = letters(rows.map((r) => r[1]).join()), heard = letters(lines.join());
    expect(_edits(reference.runes.toList(), heard.runes.toList()) / reference.runes.length, lessThan(.35));
  }, skip: _clips.isEmpty || _asr.isEmpty ? 'Set ASR and CLIPS' : false);

  test('auto-detection finds the language and still transcribes', () {
    _loadSherpa();
    const codes = ['en', 'hi', 'te', 'ta', 'kn', 'ml'];
    var right = 0, tries = 0;
    for (final code in codes) {
      final rows = File('$_detect/$code/trans.tsv').readAsLinesSync().skip(20).take(6); // Clips the 85% wasn't measured on
      for (final row in rows) {
        String? heard;
        final lines = <String>[];
        final pipeline = SpeechPipeline('assets/models', (c) {
          if (c.isFinal && c.text.isNotEmpty) lines.add(c.text);
        }, detect: {for (final c in codes.skip(1)) c: '$_detect/app-$c'}, onDetected: (d) => heard = d.language);
        final audio = [...Float32List(sampleRate), ..._level(_wav(File('$_detect/$code/${row.split('\t').first}'))), ...Float32List(sampleRate)];
        for (var i = 0; i + frameSamples <= audio.length; i += frameSamples) {
          pipeline.accept(Float32List.fromList(audio.sublist(i, i + frameSamples)));
        }
        pipeline.finish();
        pipeline.dispose();
        // ignore: avoid_print
        print('$code heard as $heard: ${lines.join(' / ')}');
        expect(heard, isNotNull);
        expect(lines, isNotEmpty); // What was said while detecting is transcribed too
        tries++;
        if (heard == code) right++;
      }
    }
    expect(right / tries, greaterThanOrEqualTo(.7));
  }, skip: _detect.isEmpty ? 'Set DETECT' : false, timeout: const Timeout(Duration(minutes: 10)));

  test('a change of language mid-session is followed, and steady speech is left alone', () {
    _loadSherpa();
    const codes = ['en', 'hi', 'te', 'ta', 'kn', 'ml'];
    final script = {'en': RegExp('[A-Za-z]'), 'hi': RegExp('[\u0900-\u097F]'), 'te': RegExp('[\u0C00-\u0C7F]'), 'ta': RegExp('[\u0B80-\u0BFF]'), 'kn': RegExp('[\u0C80-\u0CFF]'), 'ml': RegExp('[\u0D00-\u0D7F]')};
    List<Float32List> clips(String code, int from) => [
          for (final row in File('$_detect/$code/trans.tsv').readAsLinesSync().skip(from).take(3)) _level(_wav(File('$_detect/$code/${row.split('\t').first}'))),
        ];
    // Each session: three lines in one language, then three in another (or the same, which must not switch).
    for (final (a, b) in [('te', 'en'), ('en', 'hi'), ('hi', 'ta'), ('ml', 'kn'), ('ta', 'te'), ('kn', 'kn'), ('en', 'en')]) {
      final heard = <String>[];
      final lines = <String>[];
      final pipeline = SpeechPipeline('assets/models', (c) {
        if (c.isFinal && c.text.isNotEmpty) lines.add(c.text);
      }, detect: {for (final c in codes.skip(1)) c: '$_detect/app-$c'}, onDetected: (d) => heard.add(d.language));
      for (final clip in [...clips(a, 20), ...clips(b, a == b ? 23 : 20)]) {
        final audio = [...Float32List(sampleRate), ...clip];
        for (var i = 0; i + frameSamples <= audio.length; i += frameSamples) {
          pipeline.accept(Float32List.fromList(audio.sublist(i, i + frameSamples)));
        }
      }
      pipeline.accept(Float32List(sampleRate));
      pipeline.finish();
      pipeline.dispose();
      String scriptOf(String line) => codes.reduce((x, y) => script[x]!.allMatches(line).length >= script[y]!.allMatches(line).length ? x : y);
      // ignore: avoid_print
      print('$a -> $b: languages $heard; last lines in ${lines.reversed.take(2).map(scriptOf).toList()}');
      expect(heard.first, a);
      expect(heard.last, b);
      if (a == b) expect(heard, [a]); // No switching on steady speech
      expect(scriptOf(lines.last), b);
    }
  }, skip: _detect.isEmpty ? 'Set DETECT' : false, timeout: const Timeout(Duration(minutes: 20)));
}

Float32List _level(Float32List x) {
  final peak = x.fold(0.0, (m, s) => max(m, s.abs()));
  return Float32List.fromList([for (final s in x) s * .5 / peak]);
}

void _loadSherpa() {
  final dlls = '${Platform.environment['LOCALAPPDATA']}\\Pub\\Cache\\hosted\\pub.dev\\sherpa_onnx_windows-2.0.4\\windows\\x64';
  DynamicLibrary.open('$dlls\\onnxruntime.dll'); // Before Windows' own, older copy in System32 gets picked
  sherpa.initBindings(dlls);
}

int _edits(List<int> a, List<int> b) {
  var row = List.generate(b.length + 1, (j) => j);
  for (var i = 1; i <= a.length; i++) {
    final next = [i, ...List.filled(b.length, 0)];
    for (var j = 1; j <= b.length; j++) {
      next[j] = min(min(row[j] + 1, next[j - 1] + 1), row[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1));
    }
    row = next;
  }
  return row[b.length];
}
