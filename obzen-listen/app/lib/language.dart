// Which language the recogniser listens for. English ships inside the app. The Indian languages are SPRINGLab's
// streaming Zipformer models (IIT Madras, CC-BY-4.0), about 72 MB each, downloaded once when picked and offline after.
import 'dart:io';

import 'package:path_provider/path_provider.dart';

typedef Language = ({String code, String name, String native});

const english = (code: 'en', name: 'English', native: 'English');

/// Works out the language at the start of each listening session. Needs every language downloaded.
const auto = (code: 'auto', name: 'Auto-detect', native: 'Auto-detect');

const languages = <Language>[
  english,
  (code: 'hi', name: 'Hindi', native: 'हिन्दी'),
  (code: 'te', name: 'Telugu', native: 'తెలుగు'),
  (code: 'ta', name: 'Tamil', native: 'தமிழ்'),
  (code: 'kn', name: 'Kannada', native: 'ಕನ್ನಡ'),
  (code: 'ml', name: 'Malayalam', native: 'മലയാളം'),
];

/// Release holding `<code>-asr-encoder.int8.onnx` and the rest for each language.
const modelRelease = 'https://github.com/bevinkumar/OBZEN-BOT/releases/download/models-indic-v1';

/// The languages that need a download: all but English.
final indian = languages.where((language) => language != english).toList();

/// Smallest first, so the progress bar mostly follows the encoder, which is nearly all of it.
const asrFiles = ['asr-tokens.txt', 'asr-joiner.int8.onnx', 'asr-decoder.int8.onnx', 'asr-encoder.int8.onnx'];

String _join(String a, String b) => '$a${Platform.pathSeparator}$b';
Future<String> _support() async => (await getApplicationSupportDirectory()).path;
Future<File> _choice() async => File(_join(await _support(), 'language.txt'));

Future<Language> loadLanguage() async {
  try {
    final code = (await (await _choice()).readAsString()).trim();
    return [auto, ...languages].firstWhere((language) => language.code == code);
  } catch (_) {
    return english;
  }
}

Future<void> saveLanguage(Language language) async {
  final file = await _choice();
  await file.parent.create(recursive: true);
  await file.writeAsString(language.code);
}

/// Auto-detect's candidates: every downloaded language's folder, by code.
Future<Map<String, String>> detectDirectories() async => {for (final language in indian) language.code: await languageDirectory(language)};

/// Where a downloaded language's speech model lives. English has none: it uses the bundled one.
Future<String> languageDirectory(Language language) async => _join(await _support(), 'models-${language.code}-v1');

Future<bool> isDownloaded(Language language) async {
  if (language == english) return true;
  if (language == auto) {
    for (final each in indian) {
      if (!await isDownloaded(each)) return false;
    }
    return true;
  }
  final directory = await languageDirectory(language);
  for (final name in asrFiles) {
    final file = File(_join(directory, name));
    if (!await file.exists() || await file.length() == 0) return false;
  }
  return true;
}

/// Downloads [language]'s model, calling [onProgress] with 0 to 1. Each file is written under a .part name and renamed
/// when complete, so an interrupted download never leaves a file that looks finished.
Future<void> downloadLanguage(Language language, void Function(double) onProgress) async {
  if (language == auto) {
    final missing = [for (final each in indian) if (!await isDownloaded(each)) each];
    for (final (i, each) in missing.indexed) {
      await downloadLanguage(each, (progress) => onProgress((i + progress) / missing.length));
    }
    return onProgress(1);
  }
  final directory = await languageDirectory(language);
  await Directory(directory).create(recursive: true);
  final client = HttpClient()..connectionTimeout = const Duration(seconds: 20);
  try {
    for (final (i, name) in asrFiles.indexed) {
      final target = File(_join(directory, name));
      if (await target.exists() && await target.length() > 0) continue;
      final response = await (await client.getUrl(Uri.parse('$modelRelease/${language.code}-$name'))).close();
      if (response.statusCode != HttpStatus.ok) throw HttpException('HTTP ${response.statusCode} for $name');
      final partial = File('${target.path}.part');
      final sink = partial.openWrite();
      var received = 0;
      try {
        await for (final chunk in response.timeout(const Duration(seconds: 30))) {
          sink.add(chunk);
          received += chunk.length;
          if (response.contentLength > 0) onProgress((i + received / response.contentLength) / asrFiles.length);
        }
      } finally {
        await sink.close();
      }
      if (response.contentLength > 0 && received != response.contentLength) throw const HttpException('Download cut short');
      await partial.rename(target.path);
    }
    onProgress(1);
  } finally {
    client.close(force: true);
  }
}
