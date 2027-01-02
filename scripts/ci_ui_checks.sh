#!/bin/sh
# The browser checks CI runs against the demo server, in groups that take
# about the same time, so each group gets a runner of its own:
#   sh scripts/ci_ui_checks.sh <group>
# Every check in the list belongs to exactly one group; a new check joins
# the group that finishes soonest (the CI job's timings show which). The groups
# were last balanced on 14 Dec 2026, to 170-185 s each (dialog-flows and pages
# had grown to about 280 s).
set -eu
# The demo server the CI job starts; the checks that do not read it ignore it.
export HOMESTEAD_URL="${HOMESTEAD_URL:-http://127.0.0.1:4173}"

case "${1:-}" in
  dialogs-0|dialogs-1|dialogs-2)
    AUDIT_SHARD=${1#dialogs-} AUDIT_SHARDS=3 node scripts/audit_dialogs.mjs
    # Checks that moved here to even out the groups' times; each runs once, in this group only.
    case $1 in
      dialogs-0)
        HOST_MAINTENANCE_SCREENSHOTS=release-assets/pages/host-maintenance node tests/integration/host-maintenance.mjs
        node tests/integration/operator-enable.mjs
        ;;
      dialogs-1)
        SET_RESTART_SCREENSHOTS=release-assets/dialogs/set-restart node tests/integration/set-restart.mjs
        PAGE_STANDARD_SCREENSHOTS=release-assets/pages/components node tests/integration/page-components.mjs
        ;;
      dialogs-2)
        DEPLOY_FORM_SCREENSHOTS=release-assets/pages/container-deploy node tests/integration/container-deploy-form.mjs
        DASHBOARD_EDITOR_SCREENSHOTS=release-assets/pages/dashboard-editor node tests/integration/dashboard-editor.mjs
        ;;
    esac
    ;;
  dialog-flows)
    node tests/integration/audit-ready.mjs
    node tests/integration/edit-after-first-page.mjs
    node tests/integration/os-updates-hosts.mjs
    node tests/integration/ha-update-reload.mjs
    DIALOG_STANDARD_SCREENSHOTS=release-assets/dialogs/section-rail node tests/integration/dialog-section-rail.mjs
    PASSTHROUGH_SCREENSHOTS=release-assets/dialogs/passthrough node tests/integration/passthrough-devices.mjs
    VM_ISOLATION_SCREENSHOTS=release-assets/dialogs/vm-isolation node tests/integration/vm-network-isolation.mjs
    FIREWALL_SCREENSHOTS=release-assets/dialogs/firewall node tests/integration/workload-firewall.mjs
    node scripts/check_network_setup.mjs
    node scripts/check_network_edit.mjs
    node scripts/check_node_vip.mjs
    node scripts/check_image_admission.mjs
    node scripts/check_import_admission.mjs
    node scripts/check_dialog_focus.mjs
    node scripts/check_reduced_motion.mjs
    node scripts/check_shell_before_boot.mjs
    SNAPSHOT_RESTORE_SCREENSHOTS=release-assets/dialogs/snapshot-restore node tests/integration/snapshot-restore.mjs
    HOST_SELECT_SCREENSHOTS=release-assets/dialogs/host-select node tests/integration/host-select-chips.mjs
    node tests/integration/data-copies.mjs
    node tests/integration/audit-capture.mjs
    ;;
  pages)
    node scripts/audit_pages.mjs
    node tests/integration/dashboard-account.mjs
    WIDGET_OPTIONS_SCREENSHOTS=release-assets/pages/widget-options node tests/integration/dashboard-widget-options.mjs
    CUSTOM_WIDGET_SCREENSHOTS=release-assets/pages/custom-widget node tests/integration/dashboard-custom.mjs
    PORTAL_COLUMN_SCREENSHOTS=release-assets/pages/portal-columns node tests/integration/portal-widget-columns.mjs
    RESTORE_LINES_SCREENSHOTS=release-assets/pages/restore-lines node tests/integration/restore-tests-lines.mjs
    IPAM_FIT_SCREENSHOTS=release-assets/pages/ipam-fit node tests/integration/ipam-table-fits.mjs
    ROW_ACTIONS_SCREENSHOTS=release-assets/pages/row-actions node tests/integration/row-actions-edge.mjs
    UI_TABLE_SCREENSHOTS=release-assets/pages/ui-table node tests/integration/ui-table-phone.mjs
    IPAM_FIGURES_SCREENSHOTS=release-assets/pages/ipam-figures node tests/integration/ipam-figures.mjs
    node tests/integration/unread-is-not-empty.mjs
    node tests/integration/hardware-browse-host-read.mjs
    UPTIME_STRIP_SCREENSHOTS=release-assets/pages/uptime-strip node tests/integration/host-uptime-strip.mjs
    node tests/integration/settings-reads.mjs
    node tests/integration/volumes-page-reads.mjs
    ;;
  pages-dashboard)
    INSIGHTS_OUTPUT=release-assets/pages/insights node tests/integration/health-insights.mjs
    NODE_HEALTH_SCREENSHOTS=release-assets/pages/node-health node tests/integration/dashboard-node-health.mjs
    node tests/integration/node-probe-states.mjs
    DASH_WARNING_SCREENSHOTS=release-assets/pages/dashboard-warning node tests/integration/dashboard-one-warning.mjs
    RESOURCE_WIDGET_SCREENSHOTS=release-assets/pages/resources node tests/integration/dashboard-resources.mjs
    ARCHITECTURE_SCREENSHOTS=release-assets/pages/architecture node tests/integration/combined-architecture.mjs
    NOTIFICATION_SCREENSHOTS=release-assets/pages/notifications node tests/integration/mobile-notifications.mjs
    ALERT_SCREENSHOTS=release-assets/pages/alerts node tests/integration/notification-alerts.mjs
    node tests/integration/evaluate-survives-gc.mjs
    node scripts/check_dashboard_storage.mjs
    node scripts/check_collection_layouts.mjs
    SEARCH_SCREENSHOTS=release-assets/pages/global-search node scripts/check_global_search.mjs
    EDIT_SCREENSHOTS=release-assets/dialogs/container-edit node tests/integration/container-edit-steps.mjs
    ;;
  pages-setup)
    node scripts/check_setup_guide.mjs
    STORAGE_SCREENSHOTS=release-assets/pages/setup-storage node tests/integration/setup-storage-classes.mjs
    node scripts/check_demo_scenarios.mjs
    node scripts/check_launch_import_logs.mjs
    node scripts/check_mobile_pwa.mjs
    node tests/integration/setup-reach-late-focus.mjs
    node tests/integration/linked-row-then-search.mjs
    node tests/integration/linked-row-page-reads.mjs
    node tests/integration/linked-action.mjs
    node tests/integration/linked-host-address.mjs
    node scripts/check_alert_links.mjs
    node scripts/check_schedule_week_zones.mjs
    CONTAINER_SET_SCREENSHOTS=release-assets/dialogs/container-set node tests/integration/container-set.mjs
    ;;
  pages-live)
    node scripts/check_dashboard_stream.mjs
    node scripts/check_icon_retries.mjs
    node scripts/check_tooltip_reach.mjs
    node scripts/check_logos_everywhere.mjs
    node scripts/check_lh_v2_back.mjs
    node scripts/check_move_send.mjs
    VOLUME_SCREENSHOTS=release-assets/pages/planned-volumes node tests/integration/planned-container-volumes.mjs
    node tests/integration/volume-files-cleanup.mjs
    node scripts/check_update_channels.mjs
    node scripts/check_troubleshooting.mjs
    node tests/integration/navigation-aborts-reads.mjs
    HEALTH_TOOLTIP_SCREENSHOTS=release-assets/pages/health-tooltip node tests/integration/health-keeps-results.mjs
    ;;
  *)
    echo "Usage: sh scripts/ci_ui_checks.sh dialogs-0|dialogs-1|dialogs-2|dialog-flows|pages|pages-dashboard|pages-setup|pages-live" >&2
    exit 2
    ;;
esac
