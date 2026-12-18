// Setting up a mic: welcome, find it over Bluetooth, enter its code, done. No Wi-Fi, no account, no server.
// Adapted from Aesthetic Oasis's setup_app, which ships the same flow.
import 'dart:async';

import 'package:flutter/material.dart';

import 'device.dart';
import 'listen.dart';
import 'theme.dart';
import 'ui.dart';

/// The logo: a mic head with sound rings that spread out as [rings] goes from 0 to 1.
class MicMark extends StatelessWidget {
  const MicMark({super.key, required this.size, this.rings = 1, this.color = C.white});
  final double size;
  final double rings;
  final Color color;

  @override
  Widget build(BuildContext context) => SizedBox.square(
        dimension: size,
        child: Stack(alignment: Alignment.center, children: [
          for (final (i, scale) in [.62, 1.0].indexed)
            Opacity(
              opacity: (rings * 1.6 - i * .5).clamp(0, 1) * (i == 0 ? .5 : .25),
              child: Transform.scale(
                scale: .45 + (scale - .45) * rings,
                child: DecoratedBox(decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: color, width: 2)), child: SizedBox.square(dimension: size)),
              ),
            ),
          Container(
            width: size * .42,
            height: size * .42,
            decoration: BoxDecoration(shape: BoxShape.circle, color: color),
            child: Icon(Icons.mic_rounded, size: size * .26, color: color == C.white ? C.deep : C.white),
          ),
        ]),
      );
}

class WelcomeScreen extends StatelessWidget {
  const WelcomeScreen({super.key, required this.link});
  final MicLink link;

  Widget _need(IconData icon, String title, String sub, bool last, int delay) => Rise(
        delay: delay,
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 12),
          decoration: last ? null : const BoxDecoration(border: Border(bottom: BorderSide(color: C.tint))),
          child: Row(spacing: 14, children: [
            Container(width: 44, height: 44, decoration: BoxDecoration(color: C.tint, borderRadius: BorderRadius.circular(14)), child: Icon(icon, color: C.accent)),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(title, style: body(16, weight: 600)),
                Text(sub, style: body(14, color: C.ink2)),
              ]),
            ),
          ]),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context), pad = MediaQuery.paddingOf(context);
    return statusBar(
      light: true,
      child: Scaffold(
        backgroundColor: C.white,
        body: FillScroll(
          padding: EdgeInsets.zero,
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            ClipRRect(
              borderRadius: BorderRadius.vertical(bottom: Radius.elliptical(size.width / 2, 44)),
              child: ColoredBox(
                color: C.deep,
                child: Padding(
                  padding: EdgeInsets.fromLTRB(28, pad.top + 26, 28, 56),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                    Center(
                      child: TweenAnimationBuilder<double>(
                        tween: Tween(begin: 0, end: 1),
                        duration: MediaQuery.disableAnimationsOf(context) ? Duration.zero : const Duration(milliseconds: 1100),
                        curve: const Interval(.2, 1, curve: Cubic(.3, 1.4, .5, 1)),
                        builder: (_, rings, _) => MicMark(size: 96, rings: rings),
                      ),
                    ),
                    const SizedBox(height: 14),
                    Rise(delay: 180, child: Semantics(header: true, child: Text('OBZEN Listen', textAlign: TextAlign.center, style: display(38, color: C.white)))),
                    const SizedBox(height: 8),
                    Rise(delay: 250, child: Text('Live captions from a mic anywhere in the room.', textAlign: TextAlign.center, style: body(17, color: C.onDeep))),
                  ]),
                ),
              ),
            ),
            Expanded(
              child: Padding(
                padding: EdgeInsets.fromLTRB(24, 24, 24, pad.bottom + 8),
                child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                  Rise(delay: 300, child: Semantics(header: true, child: Text('Before you start', style: display(22)))),
                  const SizedBox(height: 14),
                  _need(Icons.power_rounded, 'Mic plugged in', 'A new mic waits for setup by itself', false, 350),
                  _need(Icons.bluetooth_rounded, 'Bluetooth turned on', 'The mic talks only to your phone, over Bluetooth', false, 400),
                  _need(Icons.near_me_rounded, 'Phone nearby', 'Stay within about 10 metres of the mic', true, 450),
                  const Spacer(),
                  const SizedBox(height: 14),
                  Rise(delay: 520, child: WideButton('Set up my mic', onPressed: () => Navigator.of(context).push(slideTo(FindScreen(link: link))))),
                ]),
              ),
            ),
          ]),
        ),
      ),
    );
  }
}

/// A step: back button, heading, text, content, and buttons at the bottom.
class StepPage extends StatelessWidget {
  const StepPage({super.key, required this.title, this.text, this.below, this.foot = const [], this.back = true});
  final String title;
  final String? text;
  final Widget? below;
  final List<Widget> foot;
  final bool back;

  @override
  Widget build(BuildContext context) {
    final pad = MediaQuery.paddingOf(context);
    return statusBar(
      light: false,
      child: Scaffold(
        backgroundColor: C.white,
        body: FillScroll(
          padding: EdgeInsets.only(top: pad.top + 8),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            SizedBox(
              height: 52,
              child: back
                  ? Align(
                      alignment: Alignment.centerLeft,
                      child: IconButton(tooltip: 'Back', padding: const EdgeInsets.only(left: 8), onPressed: () => Navigator.of(context).maybePop(), icon: const Icon(Icons.arrow_back_rounded, color: C.deep)),
                    )
                  : null,
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(28, 8, 28, 0),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, spacing: 10, children: [
                Rise(key: ValueKey(title), delay: 60, child: Semantics(header: true, liveRegion: true, child: Balanced(title, gutter: 56, style: display(32)))),
                if (text != null) Rise(key: ValueKey(text), delay: 120, child: Semantics(liveRegion: true, child: Text(text!, style: body(17, color: C.ink2)))),
              ]),
            ),
            ?below,
            const Spacer(),
            if (foot.isNotEmpty)
              Rise(
                delay: 190,
                child: Padding(
                  padding: EdgeInsets.fromLTRB(20, 16, 20, pad.bottom + 12),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, spacing: 4, children: foot),
                ),
              ),
          ]),
        ),
      ),
    );
  }
}

/// Checks Bluetooth, then lists the mics it hears, nearest first, for the person to choose one.
class FindScreen extends StatefulWidget {
  const FindScreen({super.key, required this.link});
  final MicLink link;

  @override
  State<FindScreen> createState() => _FindScreenState();
}

class _FindScreenState extends State<FindScreen> {
  String? _failure;
  bool _inSettings = false, _scanning = false;
  final _mics = <String, FoundMic>{};
  StreamSubscription<FoundMic>? _scan;
  late final AppLifecycleListener _lifecycle;

  @override
  void initState() {
    super.initState();
    // Coming back from the phone's settings, try again by itself.
    _lifecycle = AppLifecycleListener(onResume: () {
      if (_inSettings) {
        _inSettings = false;
        _run();
      }
    });
    _run();
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _scan?.cancel();
    super.dispose();
  }

  Future<void> _run() async {
    await _scan?.cancel();
    setState(() {
      _failure = null;
      _scanning = true;
      _mics.clear();
    });
    try {
      await widget.link.prepareBluetooth();
    } on SetupFailure catch (e) {
      if (mounted) setState(() => _failure = e.code);
      return;
    }
    if (!mounted) return;
    void ended() {
      if (!mounted) return;
      setState(() {
        _scanning = false;
        if (_mics.isEmpty) _failure = 'not_found';
      });
    }

    _scan = widget.link.scan().listen((mic) {
      if (mounted) setState(() => _mics[mic.id] = mic);
    }, onError: (_) => ended(), onDone: ended, cancelOnError: true);
  }

  Future<void> _choose(FoundMic mic) async {
    await _scan?.cancel(); // Scanning while connecting slows both down
    if (mounted) setState(() => _scanning = false);
    if (mounted) Navigator.of(context).push(slideTo(CodeScreen(link: widget.link, mic: mic)));
  }

  @override
  Widget build(BuildContext context) {
    final link = widget.link;
    final failure = switch (_failure) {
      'bluetooth_off' => ('Bluetooth is off', 'Setup needs Bluetooth. Turn it on to carry on.', 'Turn on Bluetooth', () async {
          await link.turnOnBluetooth();
          if (mounted) _run();
        }),
      'bluetooth_denied' => ('Bluetooth is not allowed', "Allow Bluetooth for OBZEN Listen in your phone's settings, then come back.", 'Open phone settings', () async {
          _inSettings = true;
          await link.openSettings();
        }),
      'not_found' => (
          "We can't find your mic",
          "Keep your phone close to it and check it's powered. If another phone is using it right now, stop listening there first.",
          'Search again',
          _run,
        ),
      _ => null,
    };
    if (failure case (final title, final text, final button, final action)) {
      return StepPage(title: title, text: text, foot: [WideButton(button, onPressed: action)]);
    }
    final mics = _mics.values.toList()..sort((a, b) => b.rssi.compareTo(a.rssi));
    return StepPage(
      title: 'Choose your mic',
      text: _scanning ? 'Looking for mics near your phone.' : 'These are the mics near your phone. The closest is first.',
      below: Padding(
        padding: const EdgeInsets.fromLTRB(20, 14, 20, 0),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          decoration: BoxDecoration(borderRadius: BorderRadius.circular(18), border: Border.all(color: C.line, width: 1.5)),
          child: Reveal(
            child: Column(children: [
              for (final (i, mic) in mics.indexed)
                Rise(
                  key: ValueKey(mic.id),
                  child: Semantics(
                    button: true,
                    excludeSemantics: true,
                    label: '${mic.name}, ${_distance(mic.rssi)}',
                    child: InkWell(
                      onTap: () => _choose(mic),
                      child: Container(
                        constraints: const BoxConstraints(minHeight: 64),
                        decoration: i == 0 ? null : const BoxDecoration(border: Border(top: BorderSide(color: C.tint))),
                        child: Row(spacing: 14, children: [
                          Container(width: 40, height: 40, decoration: BoxDecoration(color: C.tint, borderRadius: BorderRadius.circular(12)), child: const Icon(Icons.mic_rounded, color: C.accent)),
                          Expanded(
                            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                              Text(mic.name, style: body(16, weight: 600)),
                              Text(_distance(mic.rssi), style: body(14, color: C.ink2)),
                            ]),
                          ),
                          const Icon(Icons.chevron_right_rounded, color: C.ink2),
                        ]),
                      ),
                    ),
                  ),
                ),
              if (_scanning)
                Container(
                  height: 64,
                  decoration: mics.isEmpty ? null : const BoxDecoration(border: Border(top: BorderSide(color: C.tint))),
                  child: const Row(spacing: 14, children: [Skeleton(width: 40, height: 40), Expanded(child: Skeleton(height: 18))]),
                ),
            ]),
          ),
        ),
      ),
      foot: [LineButton(_scanning ? 'Searching' : 'Search again', icon: Icons.refresh_rounded, onPressed: _scanning ? null : _run)],
    );
  }

  static String _distance(int rssi) => rssi >= -60 ? 'Right next to you' : rssi >= -75 ? 'Nearby' : 'Further away';
}

/// The code that links the phone to the mic: PAIR_CODE in the firmware's config.h. Bluetooth pairing happens here
/// too, so Android asks to pair the first time.
class CodeScreen extends StatefulWidget {
  const CodeScreen({super.key, required this.link, required this.mic});
  final MicLink link;
  final FoundMic mic;

  @override
  State<CodeScreen> createState() => _CodeScreenState();
}

class _CodeScreenState extends State<CodeScreen> {
  final _code = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final code = _code.text.trim();
    if (code.isEmpty) return setState(() => _error = 'Enter the code.');
    setState(() {
      _error = null;
      _busy = true;
    });
    try {
      final mic = await widget.link.link(widget.mic.id, code);
      await saveMic(mic);
      if (mounted) Navigator.of(context).pushReplacement(slideTo(ReadyScreen(link: widget.link, mic: mic)));
    } on SetupFailure catch (e) {
      if (mounted) {
        setState(() {
          _busy = false;
          _error = switch (e.code) {
            'bad_code' => "That code didn't work. Check it and try again.",
            'wait' => 'Too many tries. Wait a few seconds, then try again.',
            'not_paired' => 'Tap Pair when your phone asks, so the mic and phone can talk privately.',
            _ => "The mic didn't answer. Stay close to it and try again.",
          };
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => StepPage(
        title: widget.mic.name,
        text: "Enter its pairing code. It's 1234 unless whoever built it chose another. Then tap Pair when your phone asks.",
        below: Padding(
          padding: const EdgeInsets.fromLTRB(28, 18, 28, 0),
          child: Field(label: 'Pairing code', controller: _code, error: _error, keyboard: TextInputType.visiblePassword, autofocus: true, action: TextInputAction.done, onSubmitted: _busy ? null : _submit),
        ),
        foot: [WideButton(_busy ? 'Linking' : 'Link', onPressed: _busy ? null : _submit)],
      );
}

/// The end of setup.
class ReadyScreen extends StatelessWidget {
  const ReadyScreen({super.key, required this.link, required this.mic});
  final MicLink link;
  final SavedMic mic;

  @override
  Widget build(BuildContext context) => StepPage(
        back: false,
        title: 'Your mic is ready',
        text: '${mic.name} is linked to this phone. Keep within about 10 metres of it while you listen.',
        below: Padding(
          padding: const EdgeInsets.only(top: 48),
          child: Center(
            child: Rise(
              delay: 160,
              child: Container(
                width: 72,
                height: 72,
                decoration: const BoxDecoration(shape: BoxShape.circle, color: C.accent),
                child: const Icon(Icons.check_rounded, size: 40, color: C.white),
              ),
            ),
          ),
        ),
        foot: [WideButton('Start listening', onPressed: () => Navigator.of(context).pushAndRemoveUntil(slideTo(ListenScreen(mic: mic, link: link)), (_) => false))],
      );
}
