// Design pieces from Aesthetic Oasis's apps (setup_app/lib/ui.dart), recoloured for OBZEN. Keep the motion the same.
import 'dart:async';

import 'package:flutter/cupertino.dart' show CupertinoPageRoute;
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'theme.dart';

const spring = Cubic(.22, .9, .24, 1);

/// Light status bar icons on green screens, dark on white ones.
Widget statusBar({required bool light, required Widget child}) => AnnotatedRegion<SystemUiOverlayStyle>(
      value: (light ? SystemUiOverlayStyle.light : SystemUiOverlayStyle.dark).copyWith(statusBarColor: const Color(0x00FFFFFF), systemNavigationBarColor: const Color(0x00FFFFFF)),
      child: child,
    );

/// Moves to the next screen, or the iPhone's own edge-swipe transition.
///
/// Forward, the new screen slides in from the right while the old one drifts left and dims. Back is the mirror image:
/// the earlier screen slides in over the old one from the left. A route can't draw over the one above it, so the
/// leaving screen is clipped to the part the incoming screen hasn't covered yet, which looks the same.
Route<T> slideTo<T>(Widget page, {String? name}) {
  final settings = RouteSettings(name: name);
  if (defaultTargetPlatform == TargetPlatform.iOS) return CupertinoPageRoute<T>(builder: (_) => page, settings: settings);
  return PageRouteBuilder<T>(
    settings: settings,
    transitionDuration: const Duration(milliseconds: 460),
    reverseTransitionDuration: const Duration(milliseconds: 460),
    pageBuilder: (_, _, _) => page,
    transitionsBuilder: (context, animation, secondary, child) {
      if (MediaQuery.disableAnimationsOf(context)) return child;
      return AnimatedBuilder(
        animation: Listenable.merge([animation, secondary]),
        child: child,
        builder: (context, child) {
          final width = MediaQuery.sizeOf(context).width;
          if (secondary.value > 0) {
            if (secondary.status == AnimationStatus.reverse) {
              // Going back, this screen slides in from the left.
              final e = spring.transform(1 - secondary.value);
              return Transform.translate(offset: Offset(-(1 - e) * width, 0), child: child);
            }
            // Going forward, this screen drifts left and dims.
            final e = spring.transform(secondary.value);
            return Transform.translate(offset: Offset(-.26 * e * width, 0), child: Opacity(opacity: 1 - .45 * e, child: child));
          }
          if (animation.status == AnimationStatus.reverse) {
            // Going back, this screen drifts right and dims, behind the one sliding in.
            final e = spring.transform(1 - animation.value);
            return ClipRect(
              clipper: _FromLeft(e * width),
              child: Transform.translate(offset: Offset(.26 * e * width, 0), child: Opacity(opacity: 1 - .45 * e, child: child)),
            );
          }
          return Transform.translate(offset: Offset((1 - spring.transform(animation.value)) * width, 0), child: child);
        },
      );
    },
  );
}

class _FromLeft extends CustomClipper<Rect> {
  _FromLeft(this.left);
  final double left;

  @override
  Rect getClip(Size size) => Rect.fromLTRB(left, 0, size.width, size.height);

  @override
  bool shouldReclip(_FromLeft old) => old.left != left;
}

/// Keeps lines close to equal length, like CSS text-wrap: balance: the narrowest width that doesn't add a line.
/// [gutter] is the page's total side padding, because these pages can't measure themselves while scrolling.
class Balanced extends StatelessWidget {
  const Balanced(String this.text, {super.key, required TextStyle this.style, required this.gutter, this.textAlign = TextAlign.start, this.maxWidth = double.infinity}) : span = null;
  const Balanced.rich(InlineSpan this.span, {super.key, required this.gutter, this.textAlign = TextAlign.start, this.maxWidth = double.infinity})
      : text = null,
        style = null;
  final String? text;
  final TextStyle? style;
  final InlineSpan? span;
  final double gutter;
  final TextAlign textAlign;
  final double maxWidth;

  @override
  Widget build(BuildContext context) {
    final screen = MediaQuery.sizeOf(context).width - gutter;
    final limit = screen < maxWidth ? screen : maxWidth;
    final painter = TextPainter(text: span ?? TextSpan(text: text, style: style), textDirection: TextDirection.ltr, textScaler: MediaQuery.textScalerOf(context));
    int lines(double width) {
      painter.layout(maxWidth: width);
      return painter.computeLineMetrics().length;
    }

    final target = lines(limit);
    var low = limit / 2, high = limit;
    for (var i = 0; i < 12 && target > 1; i++) {
      final middle = (low + high) / 2;
      if (lines(middle) > target) {
        low = middle;
      } else {
        high = middle;
      }
    }
    painter.dispose();
    final words = span != null ? Text.rich(span!, textAlign: textAlign) : Text(text!, style: style, textAlign: textAlign);
    // Rounded up, so a fraction of a pixel can't add a line.
    if (target <= 1) return words;
    // A stretching column would otherwise widen the box back out.
    return Align(alignment: textAlign == TextAlign.center ? Alignment.center : Alignment.centerLeft, widthFactor: 1, heightFactor: 1, child: SizedBox(width: high.ceilToDouble(), child: words));
  }
}

/// Presses in slightly under a finger.
class Press extends StatefulWidget {
  const Press({super.key, required this.child});
  final Widget child;

  @override
  State<Press> createState() => _PressState();
}

/// The toast at the bottom of the screen.
void say(BuildContext context, String text) {
  _toast?.remove();
  late final OverlayEntry entry;
  entry = OverlayEntry(
    builder: (_) => _Toast(
      text: text,
      onDone: () {
        if (identical(_toast, entry)) _toast = null;
        entry.remove();
      },
    ),
  );
  _toast = entry;
  Overlay.of(context, rootOverlay: true).insert(entry);
}

class _Toast extends StatefulWidget {
  const _Toast({required this.text, required this.onDone});
  final String text;
  final VoidCallback onDone;

  @override
  State<_Toast> createState() => _ToastState();
}

class _ToastState extends State<_Toast> with SingleTickerProviderStateMixin {
  late final _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 400));
  Timer? _hide;

  @override
  void initState() {
    super.initState();
    _c.forward();
    _hide = Timer(const Duration(milliseconds: 2800), () => _c.reverse().whenComplete(widget.onDone));
  }

  @override
  void dispose() {
    _hide?.cancel();
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Positioned(
        left: 16,
        right: 16,
        bottom: MediaQuery.paddingOf(context).bottom + 70,
        child: IgnorePointer(
          child: Semantics(
            liveRegion: true,
            child: AnimatedBuilder(
              animation: _c,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                decoration: BoxDecoration(color: C.deep, borderRadius: BorderRadius.circular(16)),
                child: Text(widget.text, textAlign: TextAlign.center, style: body(16, weight: 500, color: C.white).copyWith(decoration: TextDecoration.none)),
              ),
              builder: (_, child) {
                final t = spring.transform(_c.value);
                return Opacity(opacity: (_c.value * 2).clamp(0, 1), child: Transform.translate(offset: Offset(0, 16 * (1 - t)), child: child));
              },
            ),
          ),
        ),
      );
}

/// Fades content up into place, after an optional delay.
class Rise extends StatefulWidget {
  const Rise({super.key, this.delay = 0, required this.child});
  final int delay;
  final Widget child;

  @override
  State<Rise> createState() => _RiseState();
}

class _RiseState extends State<Rise> with SingleTickerProviderStateMixin {
  late final _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 620));
  Timer? _wait;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (MediaQuery.disableAnimationsOf(context)) {
      _c.value = 1;
    } else if (_wait == null && _c.value == 0) {
      _wait = Timer(Duration(milliseconds: widget.delay), _c.forward);
    }
  }

  @override
  void dispose() {
    _wait?.cancel();
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
        animation: _c,
        child: widget.child,
        builder: (_, child) {
          final t = spring.transform(_c.value);
          return Opacity(opacity: t.clamp(0, 1), child: Transform.translate(offset: Offset(0, 18 * (1 - t)), child: child));
        },
      );
}

/// A page that scrolls when it must, and otherwise fills the screen so its last item can sit at the bottom.
class FillScroll extends StatelessWidget {
  const FillScroll({super.key, required this.padding, required this.child});
  final EdgeInsets padding;
  final Widget child;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (_, box) => SingleChildScrollView(
          padding: padding,
          child: ConstrainedBox(
            constraints: BoxConstraints(minHeight: box.maxHeight - padding.vertical),
            child: IntrinsicHeight(child: child),
          ),
        ),
      );
}

class WideButton extends StatelessWidget {
  const WideButton(this.label, {super.key, required this.onPressed, this.background = C.accent, this.foreground = C.white});
  final String label;
  final VoidCallback? onPressed;
  final Color background;
  final Color foreground;

  @override
  Widget build(BuildContext context) => Press(
        child: SizedBox(
          width: double.infinity,
          child: FilledButton(
            onPressed: onPressed,
            style: FilledButton.styleFrom(backgroundColor: background, foregroundColor: foreground, overlayColor: buttonOverlay, disabledBackgroundColor: background.withValues(alpha: .6), disabledForegroundColor: foreground, minimumSize: const Size(0, 54), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16))),
            child: Text(label, textAlign: TextAlign.center, style: body(17, weight: 600, color: foreground)),
          ),
        ),
      );
}

class QuietButton extends StatelessWidget {
  const QuietButton(this.label, {super.key, required this.onPressed, this.color = C.accent, this.size = 16, this.minHeight = 44});
  final String label;
  final VoidCallback? onPressed;
  final Color color;
  final double size;
  final double minHeight;

  @override
  Widget build(BuildContext context) => Press(
        child: SizedBox(
          width: double.infinity,
          child: TextButton(
            onPressed: onPressed,
            style: TextButton.styleFrom(foregroundColor: color, overlayColor: buttonOverlay, minimumSize: Size(0, minHeight), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16))),
            child: Text(label, textAlign: TextAlign.center, style: body(size, weight: 600, color: color)),
          ),
        ),
      );
}

class _PressState extends State<Press> {
  bool _down = false;

  void _set(bool down) => setState(() => _down = down);

  @override
  Widget build(BuildContext context) => Listener(
        onPointerDown: (_) => _set(true),
        onPointerUp: (_) => _set(false),
        onPointerCancel: (_) => _set(false),
        child: AnimatedScale(scale: _down ? .975 : 1, duration: const Duration(milliseconds: 160), curve: spring, child: widget.child),
      );
}

OverlayEntry? _toast;

/// Lets a section grow and shrink smoothly when its contents change, so what's below it glides instead of jumping.
class Reveal extends StatelessWidget {
  const Reveal({super.key, required this.child});
  final Widget child;

  @override
  Widget build(BuildContext context) => AnimatedSize(
        duration: MediaQuery.disableAnimationsOf(context) ? Duration.zero : const Duration(milliseconds: 360),
        curve: spring,
        alignment: Alignment.topCenter,
        child: child,
      );
}

/// A wide outlined button, with an optional icon.
class LineButton extends StatelessWidget {
  const LineButton(this.label, {super.key, required this.onPressed, this.icon});
  final String label;
  final VoidCallback? onPressed;
  final IconData? icon;

  @override
  Widget build(BuildContext context) => Press(
        child: SizedBox(
          width: double.infinity,
          child: OutlinedButton(
            onPressed: onPressed,
            style: OutlinedButton.styleFrom(overlayColor: buttonOverlay, minimumSize: const Size(0, 54), side: const BorderSide(color: C.accent, width: 1.5), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16))),
            child: Row(mainAxisSize: MainAxisSize.min, spacing: 10, children: [
              if (icon != null) Icon(icon, color: C.accent),
              Flexible(child: Text(label, style: body(17, weight: 600, color: C.accent))),
            ]),
          ),
        ),
      );
}

class Field extends StatefulWidget {
  const Field({super.key, required this.label, required this.controller, this.error, this.hint, this.placeholder, this.secret = false, this.keyboard, this.autofill, this.action = TextInputAction.next, this.onSubmitted, this.labelEnd, this.maxLength, this.capitals = TextCapitalization.none, this.autofocus = false});
  final String label;
  final TextEditingController controller;
  final String? error;
  final String? hint;
  final String? placeholder;
  final bool secret;
  final TextInputType? keyboard;
  final String? autofill;
  final TextInputAction action;
  final VoidCallback? onSubmitted;
  final Widget? labelEnd;
  final int? maxLength;
  final TextCapitalization capitals;
  final bool autofocus;

  @override
  State<Field> createState() => _FieldState();
}

class _FieldState extends State<Field> {
  bool _shown = false, _focused = false;

  OutlineInputBorder _border(Color color) => OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: color, width: 1.5));

  @override
  Widget build(BuildContext context) {
    final bad = widget.error != null;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, spacing: 6, children: [
      Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
        Text(widget.label, style: body(14, weight: 600)),
        ?widget.labelEnd,
      ]),
      Focus(
        onFocusChange: (focused) => setState(() => _focused = focused),
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 160),
          decoration: BoxDecoration(borderRadius: BorderRadius.circular(14), boxShadow: [if (_focused && !bad) const BoxShadow(color: C.tint, spreadRadius: 3)]),
          child: TextField(
            controller: widget.controller,
            obscureText: widget.secret && !_shown,
            keyboardType: widget.keyboard,
            autofillHints: widget.autofill == null ? null : [widget.autofill!],
            textInputAction: widget.action,
            onSubmitted: (_) => widget.onSubmitted?.call(),
            autocorrect: false,
            autofocus: widget.autofocus,
            enableSuggestions: !widget.secret && widget.keyboard != TextInputType.emailAddress,
            cursorColor: C.accent,
            style: body(16),
            maxLength: widget.maxLength,
            textCapitalization: widget.capitals,
            decoration: InputDecoration(
              counterText: '',
              hintText: widget.placeholder,
              hintStyle: body(16, color: C.ink2),
              filled: true,
              fillColor: C.white,
              contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 14.4),
              enabledBorder: _border(bad ? C.error : C.line),
              focusedBorder: _border(bad ? C.error : C.accent),
              suffixIcon: widget.secret
                  ? IconButton(
                      tooltip: _shown ? 'Hide password' : 'Show password',
                      onPressed: () => setState(() => _shown = !_shown),
                      icon: Icon(_shown ? Icons.visibility_off_rounded : Icons.visibility_rounded, color: C.ink2),
                    )
                  : null,
            ),
          ),
        ),
      ),
      if (bad) Rise(key: ValueKey(widget.error), child: Text(widget.error!, style: body(14, color: C.error))) else if (widget.hint != null) Text(widget.hint!, style: body(14, color: C.ink2)),
    ]);
  }
}

/// A bottom sheet that follows the finger and settles on the app's spring.
Future<T?> showSheet<T>(BuildContext context, WidgetBuilder builder) => showModalBottomSheet<T>(
      context: context,
      useRootNavigator: true,
      isScrollControlled: true,
      backgroundColor: C.white,
      elevation: 0,
      barrierColor: C.shadow.withValues(alpha: .38),
      constraints: const BoxConstraints(maxWidth: double.infinity),
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(28))),
      sheetAnimationStyle: MediaQuery.disableAnimationsOf(context) ? AnimationStyle.noAnimation : const AnimationStyle(curve: spring, duration: Duration(milliseconds: 420), reverseCurve: Curves.easeIn, reverseDuration: Duration(milliseconds: 240)),
      builder: (sheet) => Padding(
        padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(sheet).bottom),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          SizedBox(height: 28, child: Center(child: Container(width: 40, height: 4, decoration: BoxDecoration(color: C.line, borderRadius: BorderRadius.circular(4))))),
          Flexible(
            child: SingleChildScrollView(
              padding: EdgeInsets.fromLTRB(24, 4, 24, MediaQuery.paddingOf(sheet).bottom + 16),
              child: Builder(builder: builder),
            ),
          ),
        ]),
      ),
    );

class SheetTitle extends StatelessWidget {
  const SheetTitle(this.title, {super.key, this.lead});
  final String title;
  final String? lead;

  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.start, spacing: 8, children: [
        Semantics(header: true, child: Text(title, style: display(26))),
        if (lead != null) Text(lead!, style: body(16, color: C.ink2)),
      ]);
}

/// A placeholder shape, with a soft highlight sweeping across it from left to right while something loads.
class Skeleton extends StatefulWidget {
  const Skeleton({super.key, this.width, required this.height, this.radius = 10, this.color = C.tint});
  final double? width;
  final double height;
  final double radius;
  final Color color;

  @override
  State<Skeleton> createState() => _SkeletonState();
}

class _SkeletonState extends State<Skeleton> with SingleTickerProviderStateMixin {
  late final _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 1400));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (MediaQuery.disableAnimationsOf(context)) {
      _c.stop();
    } else if (!_c.isAnimating) {
      _c.repeat();
    }
  }

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => RepaintBoundary(
        child: AnimatedBuilder(
          animation: _c,
          builder: (_, _) {
            // The highlight starts off the left edge and leaves off the right, so the loop has no visible jump.
            final at = -1.5 + 3 * _c.value;
            final shine = Color.alphaBlend(C.white.withValues(alpha: .65), widget.color);
            return Container(
              width: widget.width,
              height: widget.height,
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(widget.radius),
                gradient: LinearGradient(begin: Alignment(at - .6, 0), end: Alignment(at + .6, 0), colors: [widget.color, shine, widget.color]),
              ),
            );
          },
        ),
      );
}
