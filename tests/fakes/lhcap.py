"""Longhorn's room per host, in the shape homestead_lhcapacity.status() lists it."""


def hosts(*rooms, disk_tags=(), node_tags=()):
    """One host per room figure (GiB), each with one usable filesystem disk."""
    return {"nodes": [{"name": f"node{i}", "tags": list(node_tags),
                       "disks": [{"room_gb": room, "blocked": "", "type": "filesystem", "tags": list(disk_tags)}]}
                      for i, room in enumerate(rooms, 1)]}
