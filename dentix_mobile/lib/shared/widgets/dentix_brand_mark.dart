import 'package:flutter/material.dart';

import '../../core/theme/app_colors.dart';

/// Signature DENTIX clinical brand mark rendered with crisp vector geometry.
class DentixBrandMark extends StatelessWidget {
  final double size;
  final Color? backgroundColor;
  final Color? foregroundColor;
  final Color? borderColor;

  const DentixBrandMark({
    super.key,
    this.size = 64,
    this.backgroundColor,
    this.foregroundColor,
    this.borderColor,
  });

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final resolvedBg =
        backgroundColor ??
        AppColors.primary.withValues(alpha: isDark ? 0.16 : 0.1);
    final resolvedFg =
        foregroundColor ??
        (isDark ? AppColors.primaryLight : AppColors.primaryDark);
    final resolvedBorder =
        borderColor ??
        AppColors.primary.withValues(alpha: isDark ? 0.35 : 0.22);

    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        color: resolvedBg,
        borderRadius: BorderRadius.circular(size * 0.24),
        border: Border.all(color: resolvedBorder, width: 1.5),
      ),
      padding: EdgeInsets.all(size * 0.2),
      child: CustomPaint(
        painter: _DentixToothPainter(
          strokeColor: resolvedFg,
          accentColor: AppColors.secondary,
        ),
      ),
    );
  }
}

class _DentixToothPainter extends CustomPainter {
  final Color strokeColor;
  final Color accentColor;

  const _DentixToothPainter({
    required this.strokeColor,
    required this.accentColor,
  });

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width;
    final h = size.height;

    final strokePaint = Paint()
      ..color = strokeColor
      ..style = PaintingStyle.stroke
      ..strokeWidth = (w * 0.085).clamp(1.8, 3.2)
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;

    final toothPath = Path()
      ..moveTo(w * 0.50, h * 0.16)
      ..cubicTo(w * 0.68, h * 0.06, w * 0.88, h * 0.18, w * 0.84, h * 0.42)
      ..cubicTo(w * 0.81, h * 0.62, w * 0.77, h * 0.88, w * 0.66, h * 0.90)
      ..cubicTo(w * 0.59, h * 0.90, w * 0.56, h * 0.68, w * 0.50, h * 0.68)
      ..cubicTo(w * 0.44, h * 0.68, w * 0.41, h * 0.90, w * 0.34, h * 0.90)
      ..cubicTo(w * 0.23, h * 0.88, w * 0.19, h * 0.62, w * 0.16, h * 0.42)
      ..cubicTo(w * 0.12, h * 0.18, w * 0.32, h * 0.06, w * 0.50, h * 0.16)
      ..close();

    canvas.drawPath(toothPath, strokePaint);

    // Clinical horizon pulse inside the crown
    final accentPaint = Paint()
      ..color = accentColor
      ..style = PaintingStyle.stroke
      ..strokeWidth = (w * 0.075).clamp(1.6, 2.8)
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;

    final pulsePath = Path()
      ..moveTo(w * 0.31, h * 0.40)
      ..lineTo(w * 0.42, h * 0.40)
      ..lineTo(w * 0.48, h * 0.30)
      ..lineTo(w * 0.54, h * 0.47)
      ..lineTo(w * 0.60, h * 0.40)
      ..lineTo(w * 0.69, h * 0.40);

    canvas.drawPath(pulsePath, accentPaint);
  }

  @override
  bool shouldRepaint(covariant _DentixToothPainter oldDelegate) {
    return oldDelegate.strokeColor != strokeColor ||
        oldDelegate.accentColor != accentColor;
  }
}
