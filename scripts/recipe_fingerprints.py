"""Fingerprint only the code and layout paths that produce a package's bytes."""

import ast
import hashlib
import json
import re

LEGACY = re.compile(r'[0-9a-f]{64}')
ALWAYS = ('run', 'docker', 'install_payload', 'build_package')
OPTIONAL = (
    ('write_component_version', lambda layout: 'version_file' in layout),
    ('write_settings_manifest', lambda layout: bool(layout.get('settings_scope'))),
    ('restart_hook', lambda layout: bool(layout.get('restart_services') or layout.get('settings_scope'))),
)
CALLS = ('install_payload', 'write_component_version', 'write_settings_manifest', 'build_package')


def canonical(node):
    return ast.dump(node, annotate_fields=True, include_attributes=False)


class Recipe:
    def __init__(self, source):
        self.digest = hashlib.sha256(source).hexdigest()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node) is not None:
                node.body.pop(0)
        self.functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.calls = {name: [node for node in ast.walk(self.functions['build_feed'])
                             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                             and node.func.id == name] for name in CALLS}
        if any(len(calls) != 1 for calls in self.calls.values()):
            raise ValueError('Expected one package generation call per recipe operation')

    def fingerprint(self, layout):
        names = (*ALWAYS, *(name for name, enabled in OPTIONAL if enabled(layout)))
        nodes = [canonical(self.functions[name]) for name in names]
        calls = [self.calls[name][0] for name in CALLS if name in names]
        nodes.extend(canonical(call) for call in sorted(calls, key=lambda call: (call.lineno, call.col_offset)))
        return 'apk-v2:' + hashlib.sha256(json.dumps(nodes, separators=(',', ':')).encode()).hexdigest()


def reusable(prior, inputs, current, legacy=None):
    old = prior.get('inputs', {})
    if old == inputs:
        return True
    if any(old.get(key) != inputs.get(key) for key in (set(old) | set(inputs)) - {'recipe'}):
        return False
    old_recipe = old.get('recipe', '')
    if not LEGACY.fullmatch(old_recipe):
        return False
    # The exact old script must match the signed manifest's original full-file
    # checksum before its narrower package recipe can establish equivalence.
    original = current if old_recipe == current.digest else legacy
    return (original is not None and original.digest == old_recipe
            and original.fingerprint(inputs['layout']) == inputs['recipe'])
