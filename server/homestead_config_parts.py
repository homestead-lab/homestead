"""Homestead's own configuration, part by part, for its backup and restore
(homestead_config_backup). Linked clusters are not a part: restoring an old
shared key cuts the links."""
import homestead_auth as AUTH
import homestead_group_tiers as GROUPS
import homestead_hardware as HW
import homestead_imports as IMP
import homestead_ipam as IPAM
import homestead_mqtt as MQTT
import homestead_portal as PORTAL
import homestead_shares as SHARES
import homestead_vip_registry as VIP_REGISTRY
import homestead_vmstore as VMSTORE


def parts(default_ns, smb_ns, settings_map):
    """The parts, as homestead_config_backup.bind takes them."""
    DEFAULT_NS, SMB_NAMESPACE = default_ns, smb_ns
    return [
        {"id": "settings", "label": "Settings", "detail": "Site name, health thresholds, update policy, App Store feed",
         "objects": [("configmaps", DEFAULT_NS, settings_map)]},
        {"id": "users", "label": "Users and roles", "detail": "Every account, its role and password",
         "caution": "Replaces every account and password with the backup's, and signs everyone out. Sign in again with an account from the backup.",
         "default": False, "objects": [("secrets", DEFAULT_NS, AUTH.SECRET_NAME())]},
        {"id": "hardware", "label": "Hardware features", "detail": "Device mappings: iGPU, Coral, USB and the rest",
         "objects": [("configmaps", DEFAULT_NS, HW._hardware_map())]},
        {"id": "vips", "label": "Virtual IPs", "detail": "The saved virtual IPs, their labels and the default app virtual IP",
         "objects": [("configmaps", DEFAULT_NS, VIP_REGISTRY.VIP_MAP)]},
        {"id": "ipam", "label": "IP addresses", "detail": "Subnets, documented addresses, and the UniFi connection",
         "objects": [("configmaps", DEFAULT_NS, IPAM._map()), ("secrets", DEFAULT_NS, IPAM._secret())]},
        {"id": "mqtt", "label": "MQTT", "detail": "The broker, its credentials and what is published",
         "objects": [("configmaps", DEFAULT_NS, MQTT._map()), ("secrets", DEFAULT_NS, MQTT._secret())]},
        {"id": "portal", "label": "Portal", "detail": "Its sections and tiles",
         "objects": [("configmaps", DEFAULT_NS, PORTAL._map())]},
        {"id": "group-tiers", "label": "Group tiers", "detail": "The priority tier each Containers group gives the apps that follow it",
         "objects": [("configmaps", DEFAULT_NS, GROUPS._map())]},
        {"id": "shares", "label": "Network shares", "detail": "Shares, their options, and SMB users",
         "caution": "Restores the share settings and SMB users. The volumes they point at must still exist.",
         "objects": [("configmaps", SMB_NAMESPACE, SHARES.CONFIGMAP()), ("secrets", SMB_NAMESPACE, SHARES.SECRET())]},
        {"id": "sources", "label": "Import sources", "detail": "Unraid and Docker hosts to import from",
         "objects": [("configmaps", DEFAULT_NS, IMP._sources_map())]},
        {"id": "vmstore", "label": "VM image store", "detail": "The cloud images kept, and whether they refresh",
         "objects": [("configmaps", DEFAULT_NS, VMSTORE.CONFIGMAP)]},
    ]
