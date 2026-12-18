import 'package:flutter/material.dart';

/// OBZEN's colours. Ink replaces black. Every text pairing passes WCAG AA (ink2 on mist is 6.9:1, white on accent 6.0:1).
abstract final class C {
  static const white = Color(0xFFFFFFFF);
  static const mist = Color(0xFFF4F6FB);
  static const tint = Color(0xFFE8EDFB);
  static const line = Color(0xFFD3DBEF);
  static const glow = Color(0xFF7C95FF);
  static const accent = Color(0xFF3355E0);
  static const deep = Color(0xFF1E2F86);
  static const ink = Color(0xFF141C3D);
  static const ink2 = Color(0xFF4A5478);
  static const onDeep = Color(0xFFDCE3FF);
  static const error = Color(0xFFB3261E);
  static const shadow = Color(0xFF141C3D);
}

// Both fonts are variable, so weight comes from fontVariations. Setting fontWeight as well would thicken the text twice.
TextStyle body(double size, {double weight = 400, Color color = C.ink}) =>
    TextStyle(fontFamily: 'Figtree', fontSize: size, height: 1.45, letterSpacing: 0, color: color, fontVariations: [FontVariation.weight(weight)]);

TextStyle display(double size, {Color color = C.ink}) => TextStyle(
      fontFamily: 'BricolageGrotesque',
      fontSize: size,
      height: 1.08,
      letterSpacing: -.02 * size,
      color: color,
      fontVariations: [const FontVariation.weight(700), FontVariation.opticalSize(size.clamp(12, 96))],
    );

/// Pages stop at their ends, with no stretch or bounce.
class CalmScroll extends MaterialScrollBehavior {
  const CalmScroll();

  @override
  Widget buildOverscrollIndicator(BuildContext context, Widget child, ScrollableDetails details) => child;

  @override
  ScrollPhysics getScrollPhysics(BuildContext context) => const ClampingScrollPhysics();
}

BoxShadow softShadow({double alpha = .07, double blur = 24, double y = 8}) => BoxShadow(color: C.shadow.withValues(alpha: alpha), blurRadius: blur, offset: Offset(0, y));

ThemeData appTheme() => ThemeData(
      fontFamily: 'Figtree',
      scaffoldBackgroundColor: C.mist,
      colorScheme: const ColorScheme.light(primary: C.accent, onPrimary: C.white, secondary: C.deep, surface: C.white, onSurface: C.ink, error: C.error, shadow: C.shadow),
      textTheme: ThemeData.light().textTheme.apply(fontFamily: 'Figtree', bodyColor: C.ink, displayColor: C.ink),
      iconTheme: const IconThemeData(color: C.ink),
      // Buttons press in rather than ripple, as in the prototype.
      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
      splashFactory: NoSplash.splashFactory,
      splashColor: _clear,
      highlightColor: _clear,
      hoverColor: _clear,
      filledButtonTheme: const FilledButtonThemeData(style: _flat),
      outlinedButtonTheme: const OutlinedButtonThemeData(style: _flat),
      textButtonTheme: const TextButtonThemeData(style: _flat),
      iconButtonTheme: const IconButtonThemeData(style: _flat),
    );

const _clear = Color(0x00FFFFFF);
const _flat = ButtonStyle(splashFactory: NoSplash.splashFactory, overlayColor: WidgetStatePropertyAll(_clear), elevation: WidgetStatePropertyAll(0));

/// Passed to buttons that set a colour, which otherwise brings back a pressed tint.
const buttonOverlay = _clear;
