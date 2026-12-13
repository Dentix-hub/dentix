import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import '../../../../core/l10n/app_localizations.dart';
import '../../../../core/theme/app_colors.dart';
import '../../../../main.dart';

class MorePage extends ConsumerWidget {
  const MorePage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final l10n = AppLocalizations.of(context)!;

    return Scaffold(
      appBar: AppBar(title: Text(l10n.more), automaticallyImplyLeading: false),
      body: ListView(
        children: [
          _buildMenuItem(
            context,
            icon: Icons.payments_outlined,
            title: l10n.financialOverview,
            color: AppColors.success,
            onTap: () => context.push('/financial'),
          ),
          _buildMenuItem(
            context,
            icon: Icons.medication,
            title: l10n.prescriptions,
            color: AppColors.warning,
            onTap: () => context.push('/prescriptions'),
          ),
          _buildMenuItem(
            context,
            icon: Icons.biotech,
            title: l10n.labOrders,
            color: AppColors.primary,
            onTap: () => context.push('/lab-orders'),
          ),
          const Divider(),
          _buildMenuItem(
            context,
            icon: Icons.settings,
            title: l10n.settings,
            color: AppColors.textSecondary,
            onTap: () => context.push('/settings'),
          ),
          _buildMenuItem(
            context,
            icon: Icons.logout,
            title: l10n.logout,
            color: AppColors.error,
            onTap: () {
              // Show confirmation dialog
              showDialog(
                context: context,
                builder: (context) => AlertDialog(
                  title: Text(l10n.logout),
                  content: Text(l10n.confirmLogout),
                  actions: [
                    TextButton(
                      onPressed: () => Navigator.pop(context),
                      child: Text(l10n.cancel),
                    ),
                    TextButton(
                      onPressed: () {
                        Navigator.pop(context);
                        ref.read(authProvider.notifier).logout();
                      },
                      child: Text(
                        l10n.logout,
                        style: const TextStyle(color: AppColors.error),
                      ),
                    ),
                  ],
                ),
              );
            },
          ),
        ],
      ),
    );
  }

  Widget _buildMenuItem(
    BuildContext context, {
    required IconData icon,
    required String title,
    required Color color,
    required VoidCallback onTap,
  }) {
    final isRtl = Directionality.of(context) == TextDirection.rtl;
    return ListTile(
      leading: Icon(icon, color: color, size: 22),
      title: Text(title, style: const TextStyle(fontWeight: FontWeight.w500)),
      trailing: Icon(
        isRtl ? Icons.chevron_left : Icons.chevron_right,
        size: 20,
      ),
      onTap: onTap,
    );
  }
}
