"""What a role that may not edit apps reads of an object in Resources.

homestead_resources masks whole fields known to hold secrets, and the logins
in addresses, for every role below the one that may reveal a Secret. A role
below homestead_log_view.save_role() also reads the rest without the plain
passwords and tokens in it, by the rule its logs and an app's Edit form
follow (homestead_log_view holds that rule; this only knows where in an
object each kind of text sits):

- a variable (env), by its name as the Edit form counts it, or by what is in
  its value; an HTTP header of a probe the same way;
- a command with its arguments, one argument at a time (a password after
  --password is hidden whole), wherever an object holds one: containers,
  probes, lifecycle hooks;
- a map whose keys a person chooses (KEYED: a ConfigMap's data, a storage
  class's parameters, a volume's attributes), by its key or by what is in it;
  a file kept as binaryData is hidden whole when its text would be;
- every other text, annotations and status messages among them, by what is
  in it.

Left as written, on purpose: names, labels and keys, and the schema of a
CustomResourceDefinition, which describes fields and holds no values."""
import base64
import binascii
import re

import homestead_log_view as LOG_VIEW
import homestead_outage as OUTAGE
import homestead_value_masks as MASKS

HIDDEN = MASKS.HIDDEN
# Its address is hidden already, and it names a Secret (homestead_outage).
OUTAGE_NOTE = OUTAGE.NAMES.key(OUTAGE.KEY)
KEYED = ("data", "parameters", "volumeAttributes", "options")
# A hidden value as it is written, "•••" or "••••••" for a whole one, which a
# save refuses. Any other row of dots is a text's own (a password box's).
PLACED = re.compile(r"(?<!•)(?:•{3}|•{6})(?!•)")
DOTS = re.compile(r"•{3,}")
# What homestead_resources puts for a field it hides whole.
NOTE = re.compile(re.escape(HIDDEN) + r"(?: \(hidden[^()\n]*\))?")


def _binary(name, value):
    """A binaryData entry: as it is, or hidden whole when its text is not
    what such a role may read."""
    try:
        said = base64.b64decode(value, validate=True).decode()
    except (binascii.Error, ValueError):
        said = ""                      # no text: only its name can tell
    return value if LOG_VIEW.named(name, said or value) == (said or value) else f"{HIDDEN} (hidden)"


def hide(obj):
    """obj as such a role reads it, in place; returns the paths changed."""
    changed = []

    def put(node, key, at, shown):
        if node[key] != shown and not NOTE.fullmatch(node[key]):
            # Beside dots of the text's own it would not read as hidden to a save.
            node[key] = shown if PLACED.search(shown) else DOTS.sub(LOG_VIEW.ENVSEC.MASK, shown)
            changed.append(at)

    def command(node, at):
        lists = [(key, node[key]) for key in ("command", "args") if isinstance(node.get(key), list)]
        given = [(said, i, f"{at}{key}[{i}]") for key, said in lists for i in range(len(said)) if isinstance(said[i], str)]
        for (said, i, where), shown in zip(given, LOG_VIEW.argument_list([said[i] for said, i, _ in given])):
            put(said, i, where, shown)
        return [key for key, _ in lists]

    def walk(node, at, inside=""):
        if isinstance(node, list):
            for i, item in enumerate(node):
                if isinstance(item, str):
                    put(node, i, f"{at[:-1]}[{i}]", LOG_VIEW.named("", item))
                else:
                    walk(item, f"{at[:-1]}[{i}].", inside)
            return
        if not isinstance(node, dict):
            return
        done = command(node, at)
        name = node.get("name") if isinstance(node.get("name"), str) else None
        for key, item in node.items():
            where = f"{at}{key}"
            if key in done or (node is obj and key in ("apiVersion", "kind")):
                continue
            if key == "metadata" and isinstance(item, dict):
                notes = item.get("annotations")
                for note, said in (notes if isinstance(notes, dict) else {}).items():
                    if isinstance(said, str) and note != OUTAGE_NOTE:
                        put(notes, note, f"{where}.annotations.{note}", LOG_VIEW.named("", said))
            elif not isinstance(item, str):
                walk(item, f"{where}.", key)
            elif key == "value" and name is not None:
                put(node, key, where, (LOG_VIEW.header if inside == "httpHeaders" else LOG_VIEW.variable)(name, item))
            elif inside == "binaryData":
                put(node, key, where, _binary(key, item))
            else:
                put(node, key, where, LOG_VIEW.named(key if inside in KEYED else "", item))

    if obj.get("kind") == "Secret" and obj.get("apiVersion") == "v1":
        obj = {"metadata": obj.get("metadata")}            # its values are hidden already
    elif obj.get("kind") == "CustomResourceDefinition":
        obj = {key: obj.get(key) for key in ("metadata", "status")}
    walk(obj, "")
    return changed
