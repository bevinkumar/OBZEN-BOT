// The everyday screen: tap the orb, talk, and watch the words arrive.
import 'dart:async';
import 'dart:io';
import 'dart:isolate';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

import 'device.dart';
import 'mic_session.dart';
import 'setup.dart';
import 'speech_pipeline.dart';
import 'theme.dart';
import 'ui.dart';

const _device = MethodChannel('obzen/device');

/// Keeps the screen on while listening. Other platforms ignore it.
Future<bool> _ask(String method, [Object? argument]) async {
  try {
    return await _device.invokeMethod<bool>(method, argument) ?? true;
  } on MissingPluginException {
    return true;
  }
}

enum _Status { idle, preparing, connecting, listening, reconnecting, stopping }

class ListenScreen extends StatefulWidget {
  const ListenScreen({super.key, required this.mic, required this.link});
  final SavedMic mic;
  final MicLink link;

  @override
  State<ListenScreen> createState() => _ListenScreenState();
}

class _ListenScreenState extends State<ListenScreen> with WidgetsBindingObserver {
  late final SavedMic _mic = widget.mic;
  final _lines = <String>[];
  final _meter = ValueNotifier<MicLevel>((level: 0, speaking: false));
  _Status _status = _Status.idle;
  String _partial = '', _error = '';
  ReceivePort? _events;
  SendPort? _worker;
  Isolate? _isolate;
  Completer<void>? _stopping;
  String _fatal = ''; // Why the Bluetooth side gave up, shown once the worker has finished
  int _generation = 0;

  bool get _active => _status != _Status.idle;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) => _start());
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused || state == AppLifecycleState.detached) _stop();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    if (!(_stopping?.isCompleted ?? true)) _stopping!.complete();
    _worker?.send(null);
    _isolate?.kill(priority: Isolate.beforeNextEvent);
    _events?.close();
    _meter.dispose();
    super.dispose();
  }

  /// Copies the models out of the app bundle once, because sherpa-onnx reads files.
  Future<String> _prepareModels(int generation) async {
    final directory = Directory('${(await getApplicationSupportDirectory()).path}${Platform.pathSeparator}models-fc480-v1');
    await directory.create(recursive: true);
    for (final name in modelFiles) {
      if (generation != _generation) break;
      final target = File('${directory.path}${Platform.pathSeparator}$name');
      if (await target.exists() && await target.length() > 0) continue;
      final ByteData asset;
      try {
        asset = await rootBundle.load('assets/models/$name');
      } on FlutterError {
        throw const FormatException('The speech models are missing from this build. Run download_models.py and rebuild.');
      }
      final partial = File('${target.path}.part');
      await partial.writeAsBytes(asset.buffer.asUint8List(asset.offsetInBytes, asset.lengthInBytes), flush: true);
      await partial.rename(target.path);
    }
    return directory.path;
  }

  Future<void> _start() async {
    if (_active) return;
    final generation = ++_generation;
    final stopping = _stopping = Completer<void>();
    _fatal = '';
    setState(() {
      _status = _Status.preparing;
      _error = '';
    });
    try {
      final models = await _prepareModels(generation);
      if (!mounted || generation != _generation) return;
      final events = _events = ReceivePort();
      final worker = Completer<SendPort>();
      events.listen((message) {
        if (message is SendPort && !worker.isCompleted) return worker.complete(message);
        if (mounted && generation == _generation) _onEvent(message);
      });
      final isolate = await Isolate.spawn(runSpeechWorker, (events: events.sendPort, models: models), onExit: events.sendPort, onError: events.sendPort, debugName: 'obzen-listen');
      if (!mounted || generation != _generation) return isolate.kill(); // Stopped while it started
      _isolate = isolate;
      final port = await worker.future; // Never completes if stopped meanwhile: _reset kills the isolate
      _worker = port;
      _ask('keepScreenOn', true);
      // Bluetooth runs here on the main isolate; the worker gets the audio.
      streamFromMic(widget.link, _mic, worker: port, stop: stopping.future, onState: (state) {
        if (mounted && generation == _generation) _onEvent(state);
      }).catchError((Object e) {
        if (!mounted || generation != _generation) return;
        _fatal = e is MicFatal ? e.message : 'Listening stopped. $e';
        _stop();
      });
    } on FormatException catch (e) {
      if (mounted && generation == _generation) _reset(e.message);
    } catch (e) {
      if (mounted && generation == _generation) _reset('Could not start listening. $e');
    }
  }

  void _onEvent(Object? message) {
    switch (message) {
      case final MicLevel level:
        _meter.value = level;
      case final Caption caption:
        setState(() {
          if (caption.isFinal) {
            if (caption.text.isNotEmpty) _lines.add(caption.text);
            _partial = '';
          } else {
            _partial = caption.text;
          }
        });
      case final MicState state:
        switch (state.stage) {
          case MicStage.connecting when _status != _Status.stopping:
            setState(() => _status = _Status.connecting);
          case MicStage.listening when _status != _Status.stopping:
            setState(() {
              _status = _Status.listening;
              _error = '';
            });
          case MicStage.reconnecting when _status != _Status.stopping:
            // Still listening as far as the person is concerned: say why, and carry on.
            setState(() {
              _status = _Status.reconnecting;
              if (state.detail.isNotEmpty) _error = state.detail;
            });
          case MicStage.stopped:
            _reset(_fatal);
          case MicStage.failed:
            _reset(state.detail);
          default:
            break;
        }
      case null:
        if (_active) _reset('Listening ended unexpectedly.');
      case final List<dynamic> error:
        _reset('Listening stopped. ${error.first}');
    }
  }

  void _stop() {
    if (!_active || _status == _Status.stopping) return;
    final worker = _worker;
    if (worker == null) return _reset(_fatal);
    setState(() => _status = _Status.stopping);
    if (!(_stopping?.isCompleted ?? true)) _stopping!.complete();
    worker.send(null); // It finishes the last line, then reports stopped
  }

  void _reset(String error) {
    _generation++;
    if (!(_stopping?.isCompleted ?? true)) _stopping!.complete();
    _stopping = null;
    _events?.close();
    _events = null;
    _worker = null;
    _isolate?.kill(); // Normally already finished; this is for a stop while it was starting
    _isolate = null;
    _meter.value = (level: 0, speaking: false);
    _ask('keepScreenOn', false);
    setState(() {
      _status = _Status.idle;
      if (_partial.isNotEmpty) _lines.add(tidy(_partial));
      _partial = '';
      _error = error;
    });
  }

  Future<void> _copy() async {
    await Clipboard.setData(ClipboardData(text: _lines.join('\n')));
    if (mounted) say(context, 'Transcript copied');
  }

  /// Stops listening and waits for the session to let go of the mic, which serves one phone at a time.
  Future<void> _release() async {
    _stop();
    for (var i = 0; i < 40 && _active; i++) {
      await Future<void>.delayed(const Duration(milliseconds: 100));
    }
  }

  Future<bool> _confirm(String title, String text, String yes) async =>
      await showSheet<bool>(
        context,
        (sheet) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, spacing: 12, children: [
          SheetTitle(title, lead: text),
          const SizedBox(height: 4),
          WideButton(yes, onPressed: () => Navigator.pop(sheet, true)),
          QuietButton('Cancel', onPressed: () => Navigator.pop(sheet, false)),
        ]),
      ) ??
      false;

  Future<void> _forget() async {
    if (!await _confirm('Forget this mic?', 'It unlinks from this phone and waits to be set up again.', 'Forget mic')) return;
    await _release();
    if (!await widget.link.forget(_mic) && mounted) say(context, "Couldn't reach the mic, so it still knows this phone. Setting it up again with its code replaces that.");
    await forgetMic();
    if (mounted) Navigator.of(context).pushAndRemoveUntil(slideTo(WelcomeScreen(link: widget.link)), (_) => false);
  }

  void _settings() => showSheet<void>(
        context,
        (sheet) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, spacing: 12, children: [
          SheetTitle(_mic.name, lead: 'Linked to this phone over Bluetooth. It streams audio only to you, and the words never leave your phone.'),
          const SizedBox(height: 4),
          QuietButton('Forget this mic', color: C.error, onPressed: () {
            Navigator.pop(sheet);
            _forget();
          }),
        ]),
      );

  String get _caption => switch (_status) {
        _Status.idle => _lines.isEmpty ? 'Tap to listen' : 'Tap to listen again',
        _Status.preparing => 'Getting ready',
        _Status.connecting => 'Connecting',
        _Status.listening => 'Listening',
        _Status.reconnecting => 'Reconnecting',
        _Status.stopping => 'Finishing the last line',
      };

  @override
  Widget build(BuildContext context) {
    final pad = MediaQuery.paddingOf(context);
    return statusBar(
      light: false,
      child: Scaffold(
        backgroundColor: C.white,
        body: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: EdgeInsets.fromLTRB(24, pad.top + 14, 12, 4),
            child: Row(children: [
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, spacing: 4, children: [
                  Semantics(header: true, child: Text('Transcript', style: display(30))),
                  _StatusLine(name: _mic.name, status: _status, meter: _meter),
                ]),
              ),
              IconButton(tooltip: 'Copy transcript', onPressed: _lines.isEmpty ? null : _copy, icon: Icon(Icons.copy_rounded, color: _lines.isEmpty ? C.line : C.deep)),
              IconButton(tooltip: 'Mic settings', onPressed: _settings, icon: const Icon(Icons.tune_rounded, color: C.deep)),
            ]),
          ),
          Expanded(child: _transcript()),
          Reveal(
            child: _error.isEmpty
                ? const SizedBox(width: double.infinity)
                : Rise(
                    key: ValueKey(_error),
                    child: Container(
                      margin: const EdgeInsets.fromLTRB(20, 8, 20, 0),
                      padding: const EdgeInsets.fromLTRB(16, 14, 16, 14),
                      decoration: BoxDecoration(color: C.mist, borderRadius: BorderRadius.circular(18), border: Border.all(color: C.line, width: 1.5)),
                      child: Semantics(liveRegion: true, child: Text(_error, style: body(15, color: C.ink))),
                    ),
                  ),
          ),
          Padding(
            padding: EdgeInsets.fromLTRB(24, 14, 24, pad.bottom + 18),
            child: Column(mainAxisSize: MainAxisSize.min, spacing: 10, children: [
              Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                SizedBox(
                  width: 56,
                  child: _lines.isEmpty || _active
                      ? null
                      : IconButton(tooltip: 'Clear transcript', onPressed: () => setState(_lines.clear), icon: const Icon(Icons.delete_outline_rounded, color: C.ink2)),
                ),
                const SizedBox(width: 20),
                _Orb(status: _status, meter: _meter, onTap: _status == _Status.stopping ? null : (_active ? _stop : _start)),
                const SizedBox(width: 76),
              ]),
              AnimatedSwitcher(
                duration: const Duration(milliseconds: 260),
                child: Text(_caption, key: ValueKey(_caption), style: body(15, weight: 600, color: C.ink2)),
              ),
            ]),
          ),
        ]),
      ),
    );
  }

  Widget _transcript() {
    if (_lines.isEmpty && _partial.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 36),
          child: Column(mainAxisSize: MainAxisSize.min, spacing: 10, children: [
            Rise(child: Text(_status == _Status.listening ? 'Go ahead, I\'m listening.' : 'Your words will appear here.', textAlign: TextAlign.center, style: display(26))),
            Rise(
              delay: 80,
              child: Text(
                _status == _Status.listening ? 'Speak near the mic. Background noise is ignored.' : 'Captions appear live as you talk, and each line settles once you pause.',
                textAlign: TextAlign.center,
                style: body(16, color: C.ink2),
              ),
            ),
          ]),
        ),
      );
    }
    final count = _lines.length + (_partial.isEmpty ? 0 : 1);
    return ShaderMask(
      // The oldest lines fade out under the heading instead of being cut off.
      shaderCallback: (rect) => const LinearGradient(begin: Alignment.topCenter, end: Alignment(0, -.82), colors: [Color(0x00FFFFFF), C.white]).createShader(rect),
      blendMode: BlendMode.dstIn,
      // Lines are keyed by their number, so the live line keeps its typing progress when it settles into a final one.
      child: ListView.builder(
        reverse: true,
        padding: const EdgeInsets.fromLTRB(24, 28, 24, 12),
        itemCount: count,
        findChildIndexCallback: (key) {
          final index = count - 1 - (key as ValueKey<int>).value;
          return index >= 0 && index < count ? index : null;
        },
        itemBuilder: (_, index) {
          final line = count - 1 - index;
          final live = line == _lines.length;
          return Rise(key: ValueKey(line), child: _Line(live ? _partial : _lines[line], live: live, typed: index == 0));
        },
      ),
    );
  }
}

/// One transcript line. The newest types itself out a letter at a time, catching up within a quarter second of the
/// recogniser, with a caret while it's still being spoken. Older lines, and everything with reduced motion, show at once.
class _Line extends StatefulWidget {
  const _Line(this.text, {this.live = false, this.typed = false});
  final String text;
  final bool live;

  /// Whether this line types itself out; lines scrolled back into view don't.
  final bool typed;

  @override
  State<_Line> createState() => _LineState();
}

class _LineState extends State<_Line> with SingleTickerProviderStateMixin {
  late final _ticker = createTicker(_tick);
  late Characters _target = widget.text.characters;
  late double _shown = widget.typed ? 0 : _target.length.toDouble();
  Duration _last = Duration.zero;
  bool _caret = true;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (MediaQuery.disableAnimationsOf(context)) _shown = _target.length.toDouble();
    _run();
  }

  @override
  void didUpdateWidget(_Line old) {
    super.didUpdateWidget(old);
    if (widget.text == old.text && widget.live == old.live) return;
    final next = widget.text.characters;
    if (old.live && widget.live) {
      // The recogniser revised its guess: back up to where the old and new guesses part, then type on from there.
      var same = 0;
      final a = _target.iterator, b = next.iterator;
      while (same < _shown && a.moveNext() && b.moveNext() && a.current == b.current) {
        same++;
      }
      if (same < _shown) _shown = same.toDouble();
    }
    // Settling into the final line (now punctuated) keeps how far it had typed, so it doesn't flash.
    _target = next;
    if (MediaQuery.disableAnimationsOf(context) || _shown > _target.length) _shown = _target.length.toDouble();
    _run();
  }

  void _run() {
    final busy = widget.live || _shown < _target.length;
    if (busy && !_ticker.isActive) {
      _last = Duration.zero;
      _ticker.start();
    } else if (!busy && _ticker.isActive) {
      _ticker.stop();
    }
  }

  void _tick(Duration now) {
    final dt = (now - _last).inMicroseconds / 1e6;
    _last = now;
    final before = _shown.floor();
    final behind = _target.length - _shown;
    // At least 40 letters a second, faster when behind, so the text is never more than ~0.25 s late.
    if (behind > 0) _shown = (_shown + dt * (behind / .25).clamp(40, 2000)).clamp(0, _target.length).toDouble();
    final caret = widget.live && (now.inMilliseconds ~/ 530).isEven;
    if (_shown.floor() != before || caret != _caret) setState(() => _caret = caret);
    if (!widget.live && _shown >= _target.length) _ticker.stop();
  }

  @override
  void dispose() {
    _ticker.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: AnimatedDefaultTextStyle(
          duration: const Duration(milliseconds: 220),
          style: body(widget.live ? 22 : 20, weight: widget.live ? 500 : 400, color: widget.live ? C.accent : C.ink),
          child: Text.rich(
            TextSpan(children: [
              TextSpan(text: _target.take(_shown.floor()).toString()),
              if (widget.live) TextSpan(text: ' ▍', style: TextStyle(color: C.accent.withValues(alpha: _caret ? .55 : 0))),
            ]),
            semanticsLabel: widget.text, // Screen readers get the whole line, not the animation
          ),
        ),
      );
}

/// The mic's name with a dot that breathes while connecting and glows while someone speaks.
class _StatusLine extends StatelessWidget {
  const _StatusLine({required this.name, required this.status, required this.meter});
  final String name;
  final _Status status;
  final ValueNotifier<MicLevel> meter;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
        valueListenable: meter,
        builder: (_, level, _) {
          final live = status == _Status.listening;
          final color = live ? (level.speaking ? C.accent : C.glow) : status == _Status.idle ? C.line : C.ink2;
          return Row(spacing: 8, children: [
            AnimatedContainer(
              duration: const Duration(milliseconds: 220),
              width: 9,
              height: 9,
              decoration: BoxDecoration(shape: BoxShape.circle, color: color, boxShadow: [if (live && level.speaking) BoxShadow(color: C.glow.withValues(alpha: .6), blurRadius: 8, spreadRadius: 1)]),
            ),
            Flexible(child: Text(live && level.speaking ? '$name · hearing you' : name, overflow: TextOverflow.ellipsis, style: body(14, color: C.ink2))),
          ]);
        },
      );
}

/// The big round button. Soft rings swell with the speaker's voice; a spinner circles it while it connects.
class _Orb extends StatelessWidget {
  const _Orb({required this.status, required this.meter, required this.onTap});
  final _Status status;
  final ValueNotifier<MicLevel> meter;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final active = status != _Status.idle;
    final busy = status != _Status.idle && status != _Status.listening;
    final still = MediaQuery.disableAnimationsOf(context);
    return Semantics(
      button: true,
      label: active ? 'Stop listening' : 'Start listening',
      child: SizedBox.square(
        dimension: 132,
        child: Stack(alignment: Alignment.center, children: [
          ValueListenableBuilder(
            valueListenable: meter,
            builder: (_, level, _) {
              final swell = status == _Status.listening && !still ? (level.speaking ? level.level : level.level * .4) : 0.0;
              return Stack(alignment: Alignment.center, children: [
                for (final (i, reach) in [1.0, .55].indexed)
                  AnimatedScale(
                    duration: const Duration(milliseconds: 140),
                    curve: Curves.easeOut,
                    scale: 1 + swell * .7 * reach,
                    child: Container(
                      width: 84,
                      height: 84,
                      decoration: BoxDecoration(shape: BoxShape.circle, color: (level.speaking ? C.glow : C.tint).withValues(alpha: i == 0 ? .28 : .5)),
                    ),
                  ),
              ]);
            },
          ),
          if (busy) const SizedBox.square(dimension: 96, child: CircularProgressIndicator(strokeWidth: 3, color: C.accent, backgroundColor: C.tint)),
          Press(
            child: Material(
              color: active ? C.deep : C.accent,
              shape: const CircleBorder(),
              elevation: 0,
              child: InkWell(
                customBorder: const CircleBorder(),
                onTap: onTap,
                child: SizedBox.square(
                  dimension: 80,
                  child: AnimatedSwitcher(
                    duration: const Duration(milliseconds: 220),
                    transitionBuilder: (child, animation) => ScaleTransition(scale: animation, child: child),
                    child: Icon(active ? Icons.stop_rounded : Icons.mic_rounded, key: ValueKey(active), size: 36, color: C.white),
                  ),
                ),
              ),
            ),
          ),
        ]),
      ),
    );
  }
}
