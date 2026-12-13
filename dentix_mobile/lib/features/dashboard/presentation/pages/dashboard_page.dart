import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/intl.dart' hide TextDirection;
import '../../../../core/l10n/app_localizations.dart';

import '../../../../core/theme/app_colors.dart';
import '../../../../core/theme/app_theme.dart';
import '../controllers/dashboard_notifier.dart';
import '../../../appointments/presentation/controllers/appointment_notifier.dart';
import '../../../appointments/domain/entities/appointment_entity.dart';
import '../../../../shared/widgets/error_retry_widget.dart';

class DashboardPage extends ConsumerStatefulWidget {
  const DashboardPage({super.key});

  @override
  ConsumerState<DashboardPage> createState() => _DashboardPageState();
}

class _DashboardPageState extends ConsumerState<DashboardPage> {
  @override
  void initState() {
    super.initState();
    _loadData();
  }

  void _loadData() {
    Future.microtask(() {
      ref.read(dashboardNotifierProvider.notifier).loadDashboardStats();
      final today = DateFormat('yyyy-MM-dd').format(DateTime.now());
      ref
          .read(appointmentNotifierProvider.notifier)
          .loadAppointments(date: today);
    });
  }

  @override
  Widget build(BuildContext context) {
    final dashboardState = ref.watch(dashboardNotifierProvider);
    final l10n = AppLocalizations.of(context)!;

    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.dashboard),
        automaticallyImplyLeading: false,
        actions: [
          IconButton(onPressed: _loadData, icon: const Icon(Icons.refresh)),
        ],
      ),
      body: SafeArea(
        child: dashboardState.when(
          initial: () => const SizedBox.shrink(),
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (message) =>
              ErrorRetryWidget(message: message, onRetry: _loadData),
          loaded: (stats) => RefreshIndicator(
            onRefresh: () async => _loadData(),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              physics: const AlwaysScrollableScrollPhysics(),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    DateFormat('EEEE, MMM d').format(DateTime.now()),
                    style: AppTheme.numericStyle(
                      Theme.of(context).textTheme.headlineSmall?.copyWith(
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),
                  _buildStatsGrid(context, stats),
                  const SizedBox(height: 24),
                  _buildQuickActions(context),
                  const SizedBox(height: 24),
                  _buildSectionTitle(context, l10n.todayAppointments),
                  const SizedBox(height: 12),
                  _buildAppointmentsSection(),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildQuickActions(BuildContext context) {
    final l10n = AppLocalizations.of(context)!;
    return SizedBox(
      height: 100,
      child: ListView(
        scrollDirection: Axis.horizontal,
        children: [
          _buildQuickActionCard(
            context,
            icon: Icons.payments_outlined,
            label: l10n.financial,
            color: AppColors.success,
            onTap: () => context.push('/financial'),
          ),
          _buildQuickActionCard(
            context,
            icon: Icons.medication,
            label: l10n.prescriptions,
            color: AppColors.warning,
            onTap: () => context.push('/prescriptions'),
          ),
          _buildQuickActionCard(
            context,
            icon: Icons.biotech,
            label: l10n.labOrders,
            color: AppColors.primary,
            onTap: () => context.push('/lab-orders'),
          ),
        ],
      ),
    );
  }

  Widget _buildQuickActionCard(
    BuildContext context, {
    required IconData icon,
    required String label,
    required Color color,
    required VoidCallback onTap,
  }) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    return GestureDetector(
      onTap: onTap,
      child: Container(
        width: 104,
        margin: const EdgeInsetsDirectional.only(end: 12),
        decoration: BoxDecoration(
          color: Theme.of(context).cardColor,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(
            color: isDark ? AppColors.borderDark : AppColors.border,
          ),
        ),
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(icon, color: color, size: 22),
            const SizedBox(height: 8),
            Text(
              label,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w500),
              textAlign: TextAlign.center,
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildStatsGrid(BuildContext context, dynamic stats) {
    final l10n = AppLocalizations.of(context)!;
    return Column(
      children: [
        _buildStatCard(
          icon: Icons.payments_outlined,
          title: l10n.todayRevenue,
          value: '${stats.todayRevenue.toStringAsFixed(0)} ${l10n.currency}',
          color: AppColors.success,
          fullWidth: true,
        ),
        const SizedBox(height: 12),
        Row(
          children: [
            Expanded(
              child: _buildStatCard(
                icon: Icons.people,
                title: l10n.totalPatients,
                value: stats.totalPatients.toString(),
                color: AppColors.primary,
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _buildStatCard(
                icon: Icons.calendar_today,
                title: l10n.todayAppointments,
                value: stats.todayAppointments.toString(),
                color: AppColors.secondary,
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _buildStatCard(
                icon: Icons.pending_actions,
                title: l10n.pendingAppointments,
                value: stats.pendingAppointments?.toString() ?? '0',
                color: AppColors.warning,
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildStatCard({
    required IconData icon,
    required String title,
    required String value,
    required Color color,
    bool fullWidth = false,
  }) {
    return SizedBox(
      width: fullWidth ? double.infinity : null,
      child: Card(
        margin: EdgeInsets.zero,
        child: Padding(
          padding: EdgeInsets.all(fullWidth ? 16 : 12),
          child: fullWidth
              ? Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          title,
                          style: const TextStyle(
                            fontSize: 13,
                            color: AppColors.textSecondary,
                          ),
                        ),
                        const SizedBox(height: 4),
                        Text(
                          value,
                          style: AppTheme.numericStyle(
                            TextStyle(
                              fontSize: 24,
                              fontWeight: FontWeight.bold,
                              color: color,
                            ),
                          ),
                        ),
                      ],
                    ),
                    Icon(icon, color: color, size: 24),
                  ],
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(icon, color: color, size: 20),
                    const SizedBox(height: 10),
                    Text(
                      value,
                      style: AppTheme.numericStyle(
                        const TextStyle(
                          fontSize: 20,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      title,
                      style: const TextStyle(
                        fontSize: 11,
                        color: AppColors.textSecondary,
                      ),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ],
                ),
        ),
      ),
    );
  }

  Widget _buildSectionTitle(BuildContext context, String title) {
    return Text(
      title,
      style: Theme.of(
        context,
      ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.bold),
    );
  }

  Widget _buildAppointmentsSection() {
    final appointmentState = ref.watch(appointmentNotifierProvider);

    return appointmentState.when(
      initial: () => const SizedBox.shrink(),
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (message) => Text('Error loading appointments: $message'),
      loaded: (appointments, _, _, _, _) {
        if (appointments.isEmpty) {
          return Card(
            child: SizedBox(
              height: 100, // Compact empty state
              child: Center(
                child: Text(
                  AppLocalizations.of(context)!.noAppointmentsToday,
                  style: const TextStyle(color: AppColors.textSecondary),
                ),
              ),
            ),
          );
        }
        return Column(
          children: appointments
              .take(5)
              .map((appt) => _buildAppointmentItem(appt))
              .toList(),
        );
      },
    );
  }

  Widget _buildAppointmentItem(AppointmentEntity appointment) {
    final l10n = AppLocalizations.of(context)!;
    final isRtl = Directionality.of(context) == TextDirection.rtl;
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        leading: CircleAvatar(
          backgroundColor: AppColors.primary.withValues(alpha: 0.1),
          child: Text(
            appointment.patientName?.isNotEmpty == true
                ? appointment.patientName![0]
                : '?',
            style: const TextStyle(color: AppColors.primaryDark),
          ),
        ),
        title: Text(appointment.patientName ?? l10n.unknown),
        subtitle: Text(
          '${appointment.startTime} - ${appointment.procedureType ?? l10n.general}',
        ),
        trailing: Icon(
          isRtl ? Icons.chevron_left : Icons.chevron_right,
          color: AppColors.textDisabled,
        ),
        onTap: () => context.go('/appointments'),
      ),
    );
  }
}
