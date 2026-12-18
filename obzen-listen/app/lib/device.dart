// The mic this phone is linked to, kept in a small file, and the Bluetooth LE link to it: find, link, listen, forget.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:path_provider/path_provider.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:universal_ble/universal_ble.dart';

// These must match the firmware.
const _service = '4b267327-d476-9787-de48-5d96421d1fa0';
const _audio = '4b267327-d476-9787-de48-5d96421d1fa1';
const _control = '4b267327-d476-9787-de48-5d96421d1fa2';
const _findTimeout = Duration(seconds: 20);
const _connectTimeout = Duration(seconds: 12);
const _replyTimeout = Duration(seconds: 8);

/// Bytes in one audio notification: a 4-byte header, then 256 samples at 4 bits each.
const packetBytes = 132;

class SavedMic {
  const SavedMic({required this.name, required this.deviceId, required this.token});
  factory SavedMic.fromJson(Map<String, dynamic> json) =>
      SavedMic(name: json['name'] as String, deviceId: json['deviceId'] as String, token: json['token'] as String);

  /// The mic's Bluetooth name, such as OBZEN-Mic-04CC.
  final String name;

  /// How the phone's Bluetooth knows it (its address, on Android).
  final String deviceId;

  /// The secret this phone gave the mic when linking. The mic streams only to whoever holds it.
  final String token;

  Map<String, dynamic> toJson() => {'name': name, 'deviceId': deviceId, 'token': token};
}

/// 16 random bytes as 32 hex characters, which is what the firmware expects.
String newToken() {
  final random = Random.secure();
  return [for (var i = 0; i < 16; i++) random.nextInt(256).toRadixString(16).padLeft(2, '0')].join();
}

Future<File> _file() async => File('${(await getApplicationSupportDirectory()).path}${Platform.pathSeparator}mic.json');

Future<SavedMic?> loadMic() async {
  try {
    return SavedMic.fromJson(jsonDecode(await (await _file()).readAsString()) as Map<String, dynamic>);
  } catch (_) {
    return null; // None saved yet, unreadable, or from the Wi-Fi version: set up again.
  }
}

Future<void> saveMic(SavedMic mic) async {
  final file = await _file();
  await file.parent.create(recursive: true);
  await file.writeAsString(jsonEncode(mic.toJson()));
}

Future<void> forgetMic() async {
  final file = await _file();
  if (await file.exists()) await file.delete();
}

/// A mic heard while scanning. [rssi] is its signal strength in dBm: higher is closer.
typedef FoundMic = ({String id, String name, int rssi});

/// Why something failed: bluetooth_off, bluetooth_denied, not_found, not_paired, bad_code, wait or unlinked.
class SetupFailure implements Exception {
  SetupFailure(this.code);
  final String code;

  @override
  String toString() => 'SetupFailure($code)';
}

abstract class MicLink {
  Future<void> prepareBluetooth();
  Future<void> turnOnBluetooth();
  Future<void> openSettings();

  /// Mics nearby, as they're heard (again when their signal changes), for about 20 seconds.
  Stream<FoundMic> scan();

  /// Pairs with the mic [id] from [scan] and links it to this phone with [code]. Returns it, ready to save.
  Future<SavedMic> link(String id, String code);

  /// Connects to [mic], proves this phone's secret and streams its audio packets until the connection drops (the
  /// stream ends) or the listener cancels. Errors with SetupFailure('unlinked') if the mic no longer knows this phone.
  Stream<Uint8List> listen(SavedMic mic);

  /// Unlinks [mic] and drops the pairing. Returns false if the mic couldn't be reached.
  Future<bool> forget(SavedMic mic);
}

class BleLink implements MicLink {
  String? _freshened;

  @override
  Future<void> prepareBluetooth() async {
    try {
      await UniversalBle.requestPermissions();
    } catch (_) {
      throw SetupFailure('bluetooth_denied');
    }
    final state = await UniversalBle.getBluetoothAvailabilityState();
    if (state == AvailabilityState.unauthorized) throw SetupFailure('bluetooth_denied');
    if (state != AvailabilityState.poweredOn) throw SetupFailure('bluetooth_off');
  }

  @override
  Future<void> turnOnBluetooth() async {
    try {
      if (!await UniversalBle.enableBluetooth()) return; // They said no, and the screen explains what's still needed.
      // Saying yes only starts Bluetooth, and it takes a moment to be ready.
      for (var i = 0; i < 24; i++) {
        if (await UniversalBle.getBluetoothAvailabilityState() == AvailabilityState.poweredOn) return;
        await Future<void>.delayed(const Duration(milliseconds: 250));
      }
    } catch (_) {
      // The screen still says Bluetooth is off, and they can try again.
    }
  }

  @override
  Future<void> openSettings() => openAppSettings();

  @override
  Stream<FoundMic> scan() async* {
    final found = StreamController<FoundMic>();
    UniversalBle.onScanResult = (device) => found.add((id: device.deviceId, name: device.name ?? 'OBZEN mic', rssi: device.rssi ?? -100));
    final stop = Timer(_findTimeout, found.close);
    try {
      await UniversalBle.startScan(scanFilter: ScanFilter(withServices: [_service]));
      yield* found.stream;
    } finally {
      stop.cancel();
      UniversalBle.onScanResult = null;
      await UniversalBle.stopScan().catchError((_) {});
    }
  }

  @override
  Future<SavedMic> link(String id, String code) async {
    try {
      if (_freshened != id) {
        // A pairing left from an earlier setup may be one the mic has since forgotten, which would fail. Start fresh,
        // once per mic, so retrying a wrong code doesn't ask to pair again.
        _freshened = id;
        if (await UniversalBle.isPaired(id) == true) {
          UniversalBle.unpair(id);
          for (var i = 0; i < 20 && await UniversalBle.isPaired(id) == true; i++) {
            await Future<void>.delayed(const Duration(milliseconds: 100));
          }
        }
      }
      await UniversalBle.connect(id, timeout: _connectTimeout);
      try {
        await UniversalBle.pair(id); // Android asks "Pair with OBZEN-Mic-XXXX?" the first time
      } catch (_) {
        throw SetupFailure('not_paired');
      }
      await _ready(id);
      final token = newToken();
      final reply = await _command(id, 'link $code $token');
      if (reply == 'wrong-code') throw SetupFailure('bad_code');
      if (reply == 'wait') throw SetupFailure('wait');
      if (!reply.startsWith('linked ')) throw SetupFailure('not_found');
      return SavedMic(name: reply.substring(7), deviceId: id, token: token);
    } on SetupFailure {
      rethrow;
    } catch (e) {
      debugPrint('Linking $id failed: $e'); // Shows in adb logcat, tag flutter
      throw SetupFailure('not_found');
    } finally {
      await _disconnect(id);
    }
  }

  @override
  Stream<Uint8List> listen(SavedMic mic) async* {
    final id = mic.deviceId;
    // Switched off in the phone's settings, Android often keeps Bluetooth LE running for Google services ("BLE only"),
    // and connections would still work. Off means off: don't connect, and drop the link the moment it's switched off.
    if (await UniversalBle.getBluetoothAvailabilityState() != AvailabilityState.poweredOn) throw SetupFailure('bluetooth_off');
    final out = StreamController<Uint8List>();
    final watch = UniversalBle.connectionStream(id).listen((up) {
      if (!up) out.close();
    });
    final power = UniversalBle.availabilityStream.listen((state) {
      if (state != AvailabilityState.poweredOn) out.close();
    });
    final packets = UniversalBle.characteristicValueStream(id, _audio).listen((packet) {
      if (!out.isClosed) out.add(packet);
    });
    try {
      await UniversalBle.connect(id, timeout: _connectTimeout);
      await _ready(id);
      final reply = await _command(id, 'hello ${mic.token}');
      if (reply == 'unlinked') throw SetupFailure('unlinked');
      if (!reply.startsWith('ok ')) throw SetupFailure('not_found');
      await UniversalBle.requestConnectionPriority(id, BleConnectionPriority.highPerformance).catchError((_) {});
      await UniversalBle.subscribeNotifications(id, _service, _audio);
      yield* out.stream;
    } finally {
      await watch.cancel();
      await power.cancel();
      await packets.cancel();
      await _disconnect(id);
    }
  }

  @override
  Future<bool> forget(SavedMic mic) async {
    final id = mic.deviceId;
    var reached = false;
    try {
      await UniversalBle.connect(id, timeout: _connectTimeout);
      await _ready(id);
      final reply = await _command(id, 'hello ${mic.token}');
      reached = reply == 'unlinked'; // Already forgotten us
      if (reply.startsWith('ok ')) {
        reached = true;
        await _command(id, 'forget'); // It restarts straight after, so the reply may not make it
      }
    } catch (_) {
      // Out of reach or switched off.
    } finally {
      await _disconnect(id);
      try {
        await UniversalBle.unpair(id);
      } catch (_) {
        // Not paired any more, which is what this wanted.
      }
    }
    return reached;
  }

  /// After connecting: finds the service, asks for room for a whole audio packet, and listens for replies.
  static Future<void> _ready(String id) async {
    await UniversalBle.discoverServices(id);
    await UniversalBle.requestMtu(id, 247).catchError((_) => 0); // Android 14+ asks for this by itself
    await UniversalBle.subscribeNotifications(id, _service, _control);
  }

  /// Writes a command and waits for the mic's reply.
  static Future<String> _command(String id, String text) async {
    final reply = UniversalBle.characteristicValueStream(id, _control).first.timeout(_replyTimeout);
    try {
      await UniversalBle.write(id, _service, _control, Uint8List.fromList(utf8.encode(text)));
    } catch (_) {
      reply.ignore();
      rethrow;
    }
    return utf8.decode(await reply, allowMalformed: true);
  }

  static Future<void> _disconnect(String id) async {
    try {
      await UniversalBle.disconnect(id);
    } catch (_) {
      // Already gone.
    }
  }
}

/// A pretend mic, for trying the screens with no hardware: build with --dart-define=DEMO=true. It streams silence.
class DemoLink implements MicLink {
  DemoLink({this.problem, this.delay = const Duration(milliseconds: 900)});

  /// The Bluetooth problem to show first, until it's fixed.
  String? problem;
  final Duration delay;
  int settingsOpened = 0;

  @override
  Future<void> prepareBluetooth() async {
    if (problem != null) throw SetupFailure(problem!);
  }

  @override
  Future<void> turnOnBluetooth() async => problem = null;

  @override
  Future<void> openSettings() async => settingsOpened++;

  @override
  Stream<FoundMic> scan() async* {
    await Future<void>.delayed(delay);
    yield (id: 'demo', name: 'OBZEN-Mic-DEMO', rssi: -55);
    await Future<void>.delayed(delay);
    yield (id: 'demo2', name: 'OBZEN-Mic-0B1E', rssi: -80);
  }

  @override
  Future<SavedMic> link(String id, String code) async {
    await Future<void>.delayed(delay);
    if (code != '1234') throw SetupFailure('bad_code');
    return const SavedMic(name: 'OBZEN-Mic-DEMO', deviceId: 'demo', token: '00112233445566778899aabbccddeeff');
  }

  @override
  Stream<Uint8List> listen(SavedMic mic) async* {
    await Future<void>.delayed(delay);
    // All-zero nibbles from a zero predictor decode to silence.
    yield* Stream.periodic(const Duration(milliseconds: 16), (_) => Uint8List(packetBytes));
  }

  @override
  Future<bool> forget(SavedMic mic) async => true;
}
