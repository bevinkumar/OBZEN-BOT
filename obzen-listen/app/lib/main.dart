// OBZEN Listen: set up a mic over Bluetooth once, then see live captions of whatever it hears.
import 'package:flutter/material.dart';

import 'device.dart';
import 'listen.dart';
import 'setup.dart';
import 'theme.dart';

const _demo = bool.fromEnvironment('DEMO');

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final link = _demo ? DemoLink() : BleLink();
  final mic = await loadMic();
  runApp(ObzenListen(link: link, mic: mic));
}

class ObzenListen extends StatelessWidget {
  const ObzenListen({super.key, required this.link, this.mic});
  final MicLink link;
  final SavedMic? mic;

  @override
  Widget build(BuildContext context) => MaterialApp(
        title: 'OBZEN Listen',
        debugShowCheckedModeBanner: false,
        theme: appTheme(),
        scrollBehavior: const CalmScroll(),
        builder: (_, child) => ColoredBox(color: C.white, child: child),
        home: mic == null ? WelcomeScreen(link: link) : ListenScreen(mic: mic!, link: link),
      );
}
