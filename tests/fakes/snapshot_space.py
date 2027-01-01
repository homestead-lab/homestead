"""Supply the Longhorn disk reads for tests of creating backup artifacts."""
import urllib.parse

from homestead_recovery_space import BASE, SETTING


def with_space(read):
    def get(path, *args, **kwargs):
        if path == SETTING:
            return {"value": "20"}
        if path == BASE + "/nodes":
            disk = {"diskUUID": "disk", "storageMaximum": 100, "storageAvailable": 50}
            return {"items": [{"metadata": {"name": "host"}, "status": {"diskStatus": {"x": disk}}}]}
        if path.startswith(BASE + "/replicas?labelSelector=longhornvolume%3D"):
            volume = urllib.parse.unquote(path).rsplit("=", 1)[1]
            return {"items": [{"spec": {"volumeName": volume, "nodeID": "host", "diskID": "disk"}}]}
        return read(path, *args, **kwargs)
    return get
