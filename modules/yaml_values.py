#!/usr/bin/python3
"""Sets the values of one YAML file in another, and leaves everything else there as it stands."""

import bisect
import json
import os
import re
import tempfile
import textwrap

import yaml

DOCUMENTATION = """
module: yaml_values
short_description: Sets the values of one YAML file in another YAML file
description:
  - Each value of I(src) is set in I(dest). A mapping is followed key by key. Anything else, a list too, is one value.
  - All the rest of I(dest) stays byte for byte, comments too.
  - A value of I(dest) that is neither the one of I(src) nor the one of I(last) was set there by someone. It is named
    in C(conflicts) and nothing is written, unless I(overwrite).
  - I(dest) may hold secrets. No result, message or diff shows a value or a key of it that I(src) doesn't name.
options:
  src: {description: The YAML file that holds the values, required: true, type: path}
  dest: {description: The YAML file that gets them. It is made for its owner alone when it doesn't exist, required: true, type: path}
  last: {description: The values that an earlier run set there, type: dict, default: {}}
  overwrite: {description: Set the values over those that someone changed, type: bool, default: false}
"""

RETURN = """
conflicts: {description: The keys whose value was changed in dest, each with dots between its parts, type: list, returned: success}
settings: {description: The values of src, to be given as last at the next run, type: dict, returned: success}
"""


class Refused(Exception):
    pass


class Plain(yaml.SafeDumper):
    """Writes a value that stands in two places twice, since a name for it could be cut off from where it's used."""

    def ignore_aliases(self, data):
        return True


def quoted(dumper, text):
    """Other readers of YAML take y for true and 1e3 for a number, so what looks like either stands in quotes."""
    style = "'" if re.fullmatch(r"[yYnN]|[-+.0-9][-+.:\w]*", text) else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", text, style=style)


Plain.add_representer(str, quoted)


def dump(data, sort_keys=False):
    return yaml.dump(data, Dumper=Plain, sort_keys=sort_keys, allow_unicode=True, default_flow_style=False, width=float("inf"))


def same(one, other):
    """As YAML writes them, since Python takes 1 for True."""
    return dump(one, sort_keys=True) == dump(other, sort_keys=True)


def load(text, path):
    """The mapping a text holds. A fault is told by its line and never by what stands there."""
    try:
        data = yaml.safe_load(text)
        dump(data)                                # a value that holds itself has no end
    except yaml.YAMLError as fault:
        mark = getattr(fault, "problem_mark", None)
        raise Refused(f"NOT VALID YAML: {path}" + (f", LINE {mark.line + 1}" if mark else "")) from None
    except Exception:                             # a date such as 2026-02-31 ends in one of several faults
        raise Refused(f"NOT VALID YAML: {path}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise Refused(f"NO KEYS AT THE TOP OF: {path}")
    return data


def merge(here, wanted, last, above=""):
    """The mapping with the wanted values in it, and the names of those that someone changed there."""
    result, conflicts = dict(here), []
    for key, value in wanted.items():
        now, before = here.get(key), last.get(key)
        empty = now is None and not (key in here and key in last)             # nothing there, unless someone emptied it
        if isinstance(value, dict) and (empty or isinstance(now, dict)):
            result[key], found = merge(now or {}, value, before if isinstance(before, dict) else {}, f"{above}{key}.")
            conflicts += found
        else:
            if not empty and not same(now, value) and not (key in last and same(now, before)):
                conflicts.append(f"{above}{key}")
            result[key] = value
    return result, conflicts


def places(text, node, tokens):
    """For each key of a mapping, the part of the text to write anew when its value changes, what follows the value on its line, and
    the value if that stands there and not under a name elsewhere. Then the place where a new key can go."""
    column = node.value[0][0].start_mark.column
    begins = [token.start_mark.index for token in tokens]
    starts = [key.start_mark.index for key, _ in node.value] + [node.end_mark.index]
    found, after = {}, 0
    for (key, value), start, following in zip(node.value, starts, starts[1:]):
        own = key.end_mark.index <= value.start_mark.index < following
        if node.flow_style:                       # {a: 1} or JSON: the value alone
            start, end = value.start_mark.index, value.end_mark.index
            after, tail = end, ""
        else:                                     # the lines of the key and its value
            stop = end = tokens[bisect.bisect_left(begins, following) - 1].end_mark.index
            if text[end - 1] != "\n":             # a text block ends behind its last line already
                end = text.index("\n", end) + 1
            tail = text[stop:end]
            after = at = end
            for line in text[end:following].splitlines(keepends=True):
                at += len(line)
                if line.lstrip().startswith("#") and len(line) - len(line.lstrip()) >= column:
                    after = at                    # a comment inside this mapping stays with what stands above it
        found[key.value] = (start, end, tail, value if own else None)
    return found, after


def edits(text, node, tokens, here, result):
    """What to write where, as (start, end, text), so that a mapping in the text holds the result."""
    column = node.value[0][0].start_mark.column
    there, after = places(text, node, tokens)
    changed = [key for key in result if key not in here or not same(here[key], result[key])]
    added = {key: result[key] for key in changed if key not in here or key not in there}
    found = []
    if added:
        new = ", " + json.dumps(added, ensure_ascii=False)[1:-1] if node.flow_style else textwrap.indent(dump(added), " " * column)
        found.append((after, after, new))
    for key in changed:
        if key in added:
            continue
        start, end, tail, value = there[key]
        if isinstance(value, yaml.MappingNode) and value.value and isinstance(result[key], dict):
            found += edits(text, value, tokens, here[key], result[key])
        elif node.flow_style:
            found.append((start, end, json.dumps(result[key], ensure_ascii=False)))
        else:
            new = textwrap.indent(dump({key: result[key]}), " " * column)[column:]
            if not here[key] and isinstance(result[key], dict):
                new = new.replace("\n", tail or "\n", 1)  # the comment beside an empty section stays beside it
            found.append((start, end, new))
    return found


def written(text, here, result):
    """The text with the result in it, and all that holds nothing new as it was."""
    if text and not text.endswith("\n"):
        text += "\n"
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if root is None:                              # nothing, or comments alone
        return text + dump(result)
    if not isinstance(root, yaml.MappingNode) or not root.value:              # null or {}
        rest = text[root.end_mark.index:]
        return text[:root.start_mark.index] + dump(result).rstrip("\n") + (rest or "\n")
    # From the end of the text to its start. Where two begin at one place, a value written anew goes before lines that are
    # added, and the lines of the outer mapping before those of the inner one, which so come to stand above them.
    tokens = list(yaml.scan(text, Loader=yaml.SafeLoader))
    for start, stop, new in sorted(edits(text, root, tokens, here, result), key=lambda edit: (-edit[0], -edit[1])):
        text = text[:start] + new + text[stop:]
    return text


def set_values(source, text, last, overwrite, dest):
    """The new text of dest, the conflicts, and the values set."""
    wanted = load(source, "the file of the repository")
    try:
        plain = same(json.loads(json.dumps(wanted, allow_nan=False)), wanted)
    except (TypeError, ValueError):
        plain = False
    if not plain:
        raise Refused("ONLY TEXTS, NUMBERS, TRUE, FALSE, NULL, LISTS AND MAPPINGS CAN BE SET, WITH A TEXT AS EACH KEY")
    here = load(text, dest)
    result, conflicts = merge(here, wanted, last)
    if same(here, result) or (conflicts and not overwrite):
        return text, conflicts, wanted
    try:
        new = written(text, here, result)
        right = same(load(new, dest), result)
    except Exception:                             # a form of YAML that the code above doesn't know
        right = False
    if not right:
        raise Refused(f"THE VALUES CAN'T BE SET WITHOUT TOUCHING THE REST OF: {dest}")
    return new, conflicts, wanted


def read(path):
    try:
        with open(path, encoding="utf-8", newline="") as file:
            return file.read()
    except UnicodeDecodeError:
        raise Refused(f"NOT A TEXT IN UTF-8: {path}") from None


def main():
    from ansible.module_utils.basic import AnsibleModule      # here, so that a test reads the rest without Ansible

    module = AnsibleModule(
        argument_spec={
            "src": {"type": "path", "required": True},
            "dest": {"type": "path", "required": True},
            "last": {"type": "dict", "default": {}},
            "overwrite": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    source, dest = module.params["src"], module.params["dest"]
    os.umask(0o077)                                           # a file or a folder made here is its owner's alone
    try:
        if os.path.islink(source) or not os.path.isfile(source):
            raise Refused(f"NOT A PLAIN FILE OF THE REPOSITORY: {source}")
        if os.path.lexists(dest) and (os.path.islink(dest) or not os.path.isfile(dest)):
            raise Refused(f"NOT A PLAIN FILE ON THE BOX: {dest}")
        old = read(dest) if os.path.exists(dest) else ""
        new, conflicts, settings = set_values(read(source), old, module.params["last"], module.params["overwrite"], dest)
    except Refused as fault:
        module.fail_json(msg=str(fault))
    if new != old and not module.check_mode:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        handle, made = tempfile.mkstemp(dir=module.tmpdir)
        with open(handle, "w", encoding="utf-8", newline="") as file:
            file.write(new)
        module.atomic_move(made, dest)                        # keeps the owner and the mode of a file that was there
    module.exit_json(changed=new != old, conflicts=conflicts, settings=settings)


if __name__ == "__main__":
    main()
