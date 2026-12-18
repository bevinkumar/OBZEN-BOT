// The app's ADPCM decoder against a copy of the firmware's encoder (obzen_mic.ino, Adpcm::encode and encodePacket).
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:obzen_listen/mic_session.dart';

const _steps = [
  7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, //
  157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552,
  1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487,
  12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
];
const _indexStep = [-1, -1, -1, -1, 2, 4, 6, 8];

class _Encoder {
  int predictor = 0, index = 0;

  int encode(int sample) {
    final step = _steps[index];
    var diff = sample - predictor, code = 0;
    if (diff < 0) {
      code = 8;
      diff = -diff;
    }
    var delta = step >> 3;
    if (diff >= step) {
      code |= 4;
      diff -= step;
      delta += step;
    }
    if (diff >= step >> 1) {
      code |= 2;
      diff -= step >> 1;
      delta += step >> 1;
    }
    if (diff >= step >> 2) {
      code |= 1;
      delta += step >> 2;
    }
    predictor = (code & 8 != 0 ? predictor - delta : predictor + delta).clamp(-32768, 32767);
    index = (index + _indexStep[code & 7]).clamp(0, 88);
    return code;
  }

  Uint8List packet(int seq, List<int> pcm) {
    final out = Uint8List(132);
    out[0] = seq;
    out[1] = index;
    ByteData.sublistView(out).setInt16(2, predictor, Endian.little);
    for (var i = 0; i < 256; i += 2) {
      out[4 + i ~/ 2] = encode(pcm[i]) | encode(pcm[i + 1]) << 4;
    }
    return out;
  }
}

void main() {
  // Speech-like: two tones with a swelling envelope, plus a little noise.
  final random = Random(1);
  final pcm = [
    for (var i = 0; i < 256 * 40; i++)
      (12000 * sin(i / 80) * (sin(2 * pi * 220 * i / 16000) + .5 * sin(2 * pi * 1250 * i / 16000)) + random.nextInt(400) - 200).round().clamp(-32768, 32767),
  ];
  final encoder = _Encoder();
  final packets = [for (var p = 0; p < 40; p++) encoder.packet(p, pcm.sublist(p * 256, p * 256 + 256))];

  double snr(List<int> reference, List<double> decoded) {
    var signal = 0.0, noise = 0.0;
    for (var i = 0; i < reference.length; i++) {
      signal += reference[i] * reference[i].toDouble();
      final error = reference[i] - decoded[i] * 32768;
      noise += error * error;
    }
    return 10 * log(signal / noise) / ln10;
  }

  test('decodes what the firmware encodes', () {
    final decoded = [for (final p in packets) ...decodePacket(p)!];
    expect(decoded.length, pcm.length);
    expect(snr(pcm, decoded), greaterThan(20));
  });

  test('a lost packet does not garble the next', () {
    final alone = decodePacket(packets[20])!;
    expect(snr(pcm.sublist(20 * 256, 21 * 256), alone), greaterThan(20));
  });

  test('rejects what is not a packet', () {
    expect(decodePacket(Uint8List(131)), isNull);
    expect(decodePacket(Uint8List(132)..[1] = 89), isNull);
    expect(decodePacket(Uint8List(132)), everyElement(0.0)); // The demo's silence
  });
}
