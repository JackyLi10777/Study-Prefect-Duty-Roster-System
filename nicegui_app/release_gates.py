"""Source-owned release checklist, shared by report writers and all consumers.

This contract covers the existing runner. Further mobile/Public/Viewer gates
must be added with their producers; this is not the complete prelaunch matrix.
"""
from __future__ import annotations

import argparse
import ast
import base64
from email.parser import BytesParser
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace
from xml.etree import ElementTree

GATE_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "scripts" / "release-gates.json"


def _parse_strict_json(raw: bytes) -> object:
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field.")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("Invalid JSON constant.")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                          parse_constant=reject_constant)
    except (RecursionError, UnicodeError) as error:
        raise ValueError("Invalid JSON document.") from error


def read_strict_json(path: Path) -> object:
    return _parse_strict_json(path.read_bytes())


def load_gate_manifest(path: Path = GATE_MANIFEST_PATH) -> dict[str, object]:
    payload = read_strict_json(path)
    if not isinstance(payload, dict) or set(payload) != {"schemaVersion", "reportSchemaVersion", "requiredChecks"}:
        raise ValueError("Invalid release gate manifest shape.")
    names = payload["requiredChecks"]
    if (type(payload["schemaVersion"]) is not int or payload["schemaVersion"] != 1
            or type(payload["reportSchemaVersion"]) is not int or payload["reportSchemaVersion"] != 4
            or not isinstance(names, list) or not names
            or any(not isinstance(name, str) or re.fullmatch(r"[a-z][a-z0-9_]*", name) is None for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Invalid release gate manifest identities or version.")
    return payload


_MANIFEST = load_gate_manifest()
RELEASE_REPORT_SCHEMA_VERSION = _MANIFEST["reportSchemaVersion"]
REQUIRED_CHECK_IDENTITIES = tuple(_MANIFEST["requiredChecks"])
GATE_MANIFEST_BINDING = {
    "version": _MANIFEST["schemaVersion"],
    # Canonical JSON binds meaning, independent of Windows checkout newlines.
    "fingerprint": hashlib.sha256(json.dumps(_MANIFEST, sort_keys=True, separators=(",", ":"),
                                              ensure_ascii=True).encode("utf-8")).hexdigest(),
}

# Retained outputs of the four existing questionnaire gates. These names bind
# preservation only; producer consumers still own the behavioral assertions.
# An offline parity control ties this allocation to the launcher declarations.
QUESTIONNAIRE_GENERAL_OUTPUTS = {
    "controls": ("network-controls.json", "output.txt"),
    "validator": ("python-validator-results.json", "output.txt"),
    "component": ("component.json", "output.txt"),
    "form": ("journey/report.json", *(f"journey/{prefix}{engine}-{locale}-{viewport}.png"
        for engine in ("chromium", "webkit") for locale in ("zh-HK", "en")
        for viewport in ("390x844", "1280x900") for prefix in ("", "head-")), "output.txt"),
}

# Required preservation, not new release gates or changed behavioral budgets.
GENERAL_GATE_OUTPUTS = {
    'security_gates': ('dependency-inputs.json', 'dependency-observations.json', 'dependency-scopes.json'),
    'dependency_integrity': ('dependency-inputs.json', 'dependency-observations.json', 'toolchain-verification/report.json', 'toolchain-verification/inventory.json'),
    'cloudflare_gateway_tests': ('cloudflare-gateway.xml',),
    'automated_test_suite': ('full-pytest.xml', 'full-pytest-accounting.json'),
    'verify_runtime_performance': ('runtime-performance-report.json',),
    'verify_nicegui_write_pipeline': ('report.json', 'desktop-draft.png', 'mobile-restored.png'),
    'verify_nicegui_partial_backup': ('report.json', 'mobile-read-only.png'),
    'verify_nicegui_ui': ('capture-index.json',),
    'verify_nicegui_mobile': ('capture-index.json',),
    'rc31_theme_control_browser': ('verification.json',),
    'verify_unified_guest_ui': ('verification.json',),
}


def general_capture_allocation(source_path, progress=False):
    """Resolve only the producer's supported literal capture declarations."""
    if type(progress) is not bool:
        raise ValueError('Invalid progress allocation.')
    tree = ast.parse(Path(source_path).read_text(encoding='utf-8'))
    prefixes = {'OUTPUT_ROOT': '', 'SCREENSHOT_DIR': ''}
    names, paths, targets, result = set(), set(), set(), []
    def allocated(name):
        return name.endswith('_SCREENSHOT') or name in ('PERFORMANCE_EVIDENCE_PATH', 'COMPONENT_EVIDENCE_DIR', 'SOUND_EVIDENCE_PATH')
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        declarations = [item for target in node.targets for item in ast.walk(target)
                        if isinstance(item, ast.Name) and allocated(item.id)]
        if not declarations:
            continue
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            raise ValueError('Unsupported capture declaration.')
        target, value = node.targets[0], node.value
        if target.id in names:
            raise ValueError('Duplicate capture declaration.')
        names.add(target.id); targets.add(id(target))
        if (not isinstance(value, ast.BinOp) or not isinstance(value.op, ast.Div)
                or not isinstance(value.left, ast.Name) or value.left.id not in prefixes
                or not isinstance(value.right, ast.Constant) or type(value.right.value) is not str):
            raise ValueError('Unsupported capture value.')
        leaf = _general_relative(value.right.value)
        path = _general_relative('/'.join(filter(None, (prefixes[value.left.id], leaf))))
        if target.id == 'COMPONENT_EVIDENCE_DIR':
            if value.left.id not in ('OUTPUT_ROOT', 'SCREENSHOT_DIR'):
                raise ValueError('Unsupported capture directory.')
            prefixes[target.id] = path
            continue
        if path.casefold() in paths or path.casefold() == 'capture-index.json':
            raise ValueError('Duplicate capture path.')
        paths.add(path.casefold())
        if target.id != 'PROGRESS_SCREENSHOT' or progress:
            result.append(path)
    if not result or any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
            and allocated(node.id) and id(node) not in targets for node in ast.walk(tree)):
        raise ValueError('Missing or unsupported capture allocation.')
    return tuple(result)


def _general_relative(value):
    if (type(value) is not str or not value or '\\' in value or ':' in value
            or value.startswith('/') or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('Invalid retained relative path.')
    return value


def general_gate_output_allocation(name, source, *, progress, read_json):
    """Shared producer/consumer obligations, including report-linked artifacts.

    read_json reads the original or retained gate-relative report. Absolute
    references are resolved against its declared original root, never opened.
    """
    if name not in REQUIRED_CHECK_IDENTITIES or type(progress) is not bool:
        raise ValueError('Unknown gate or progress setting.')
    paths = list(GENERAL_GATE_OUTPUTS.get(name, ()))
    if name == 'security_gates':
        from scripts.official_osv_retained import required_outputs
        paths.extend(required_outputs(read_json))
    elif name == 'dependency_integrity':
        from scripts.official_osv_retained import INTEGRITY_FIXED
        paths.extend(INTEGRITY_FIXED)
    elif name in ('verify_nicegui_ui', 'verify_nicegui_mobile'):
        expected = general_capture_allocation(source / 'scripts' / (name + '.py'), progress)
        index = read_json('capture-index.json')
        if (type(index) is not dict or set(index) != {'schemaVersion', 'files'}
                or type(index['schemaVersion']) is not int or index['schemaVersion'] != 1
                or type(index['files']) is not list):
            raise ValueError('Invalid capture index.')
        entries = []
        for row in index['files']:
            if type(row) is not dict or set(row) != {'path', 'bytes', 'sha256'} or type(row['bytes']) is not int or row['bytes'] < 0:
                raise ValueError('Invalid capture entry.')
            entries.append(_general_relative(row['path'])); _evidence_digest(row['sha256'])
        if len(entries) != len(set(item.casefold() for item in entries)) or set(entries) != set(expected):
            raise ValueError('Incomplete source-declared captures.')
        paths.extend(entries)
    elif name in ('rc31_theme_control_browser', 'verify_unified_guest_ui'):
        report = read_json('verification.json')
        if type(report) is not dict:
            raise ValueError('Invalid browser report.')
        if name == 'verify_unified_guest_ui':
            captures = report.get('screenshots')
            expected = {'desktopLight': 'unified-guest-desktop-light.png',
                        'desktopDark': 'unified-guest-desktop-dark.png', 'mobileDark': 'unified-guest-mobile-dark.png'}
            if type(captures) is not dict or set(captures) != set(expected):
                raise ValueError('Incomplete unified-access captures.')
            roots = set()
            for key, filename in expected.items():
                path = _evidence_path(captures[key])
                if path.name != filename:
                    raise ValueError('Wrong unified-access capture.')
                roots.add(str(path.parent).casefold()); paths.append(filename)
            if len(roots) != 1:
                raise ValueError('Unified-access capture roots differ.')
        else:
            root = _evidence_path(report.get('evidenceRoot'))
            expected = {f'{actor}-{viewport}-os-{theme}': (3, 'serverLog')
                for actor in ('admin', 'guest') for viewport in ('desktop', 'mobile') for theme in ('light', 'dark')}
            expected.update({f'{actor}-desktop-{mode}': (1, 'serverLog') for actor in ('admin', 'guest')
                             for mode in ('reduced-motion', 'forced-colours')})
            expected.update({f'public-to-{actor}-os-{theme}': (2, 'originLog')
                             for actor in ('admin', 'guest') for theme in ('light', 'dark')})
            cases = report.get('cases')
            if (report.get('status') != 'pass' or type(cases) is not list or len(cases) != len(expected)
                    or any(type(case) is not dict for case in cases)
                    or {case.get('case') for case in cases} != set(expected)):
                raise ValueError('Incomplete RC31 case identities.')
            for case in cases:
                count, log_field = expected[case['case']]
                captures = [case.get('screenshot')] if count == 1 else case.get('screenshots')
                if type(captures) is not list or len(captures) != count:
                    raise ValueError('Incomplete RC31 captures.')
                references = [(item, False) for item in captures] + [(case.get(log_field), True)]
                if log_field == 'originLog':
                    references.append((case.get('workerLog'), True))
                for reference, log in references:
                    path = _evidence_path(reference)
                    if not path.is_relative_to(root):
                        raise ValueError('RC31 reference escapes original allocation.')
                    relative = _general_relative(path.relative_to(root).as_posix())
                    paths.append(relative)
                    if log:
                        paths.append(relative + '.closure.json')
    if len(paths) != len(set(path.casefold() for path in paths)):
        raise ValueError('Duplicate gate output allocation.')
    return tuple(paths)


def validate_dependency_output_inventory(name, inventory, prefix, allowed):
    """No top-level retained row may hide outside a dependency check's outputs."""
    if name in ('security_gates','dependency_integrity'):
        complete = {item.casefold() for item in inventory if item.casefold().startswith(prefix.casefold())}
        if complete != {item.casefold() for item in allowed}:
            raise ValueError('Unknown or missing retained dependency gate artifact.')


def _junit_root(raw):
    """One UTF-8-only parser boundary; DTDs and entity declarations are refused."""
    text = raw.decode('utf-8-sig')
    if '\x00' in text or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
        raise ValueError('Unsupported JUnit XML.')
    # Bandit cannot infer the preceding UTF-8/NUL/DTD/entity admission boundary.
    parser = ElementTree.XMLParser()  # nosec B314: all DTD/entity declarations are rejected before construction.
    parser.feed(text)
    return parser.close()


def validate_general_junit(raw, accounting=None):
    """Validate complete successful XML, without changing pytest selection."""
    root = _junit_root(raw)
    if root.tag != 'testsuites' or len(root) != 1 or root[0].tag != 'testsuite':
        raise ValueError('Invalid pytest JUnit suite.')
    suite = root[0]; cases = suite.findall('testcase')
    identities = [(case.get('classname'), case.get('name')) for case in cases]
    if (not cases or len(identities) != len(set(identities)) or any(not all(row) for row in identities)
            or suite.get('errors') != '0' or suite.get('failures') != '0'
            or suite.get('skipped') != str(len(suite.findall('testcase/skipped')))
            or suite.findall('.//error') or suite.findall('.//failure')):
        raise ValueError('Incomplete or unsuccessful pytest JUnit evidence.')
    if any(child.tag not in ('testcase', 'properties', 'system-out', 'system-err') for child in suite):
        raise ValueError('Unsupported JUnit content.')
    if accounting is None:
        # Historical XML alone cannot prove an expanded subtest aggregate.
        if suite.get('tests') != str(len(cases)):
            raise ValueError('Missing pytest subtest accounting.')
    else:
        from scripts.pytest_accounting import validate_accounting
        if re.fullmatch(r'[1-9][0-9]*', suite.get('tests', '')) is None:
            raise ValueError('Invalid pytest framework aggregate.')
        skipped = [(case.get('classname'), case.get('name'))
                   for case in cases for _ in case.findall('skipped')]
        validate_accounting(accounting, identities, suite.get('tests'), skipped)
    return identities


def general_report_obligations(name, source):
    """Read existing observation identities without importing a runtime producer."""
    tree=ast.parse((source/'scripts'/(name+'.py')).read_text(encoding='utf-8'))
    if name=='verify_runtime_performance':
        nodes=[node.value for node in ast.walk(tree) if isinstance(node,ast.Assign)
               and any(isinstance(target,ast.Name) and target.id=='metrics' for target in node.targets)
               and isinstance(node.value,ast.Dict)]
        if len(nodes)!=1 or any(not isinstance(key,ast.Constant) or type(key.value) is not str for key in nodes[0].keys):
            raise ValueError('Unsupported runtime metric declarations.')
        result=[key.value for key in nodes[0].keys]
        if len(result)!=10 or len(set(result))!=10:raise ValueError('Runtime metric identity drift.')
        return result
    calls=[]
    for node in ast.walk(tree):
        if not isinstance(node,ast.Call):continue
        selected=(name=='verify_nicegui_write_pipeline' and isinstance(node.func,ast.Name) and node.func.id=='completed')
        if name=='verify_nicegui_partial_backup':
            selected=ast.unparse(node.func)=="report['completed'].append"
        if selected:
            if len(node.args)!=1 or node.keywords or not isinstance(node.args[0],ast.Constant) or type(node.args[0].value) is not str:
                raise ValueError('Unsupported write journey declaration.')
            calls.append((node.lineno,node.args[0].value))
    result=[value for _,value in sorted(calls)]
    if len(result)!=(8 if name=='verify_nicegui_write_pipeline' else 3) or len(set(result))!=len(result):
        raise ValueError('Write journey identity drift.')
    return result


def _dependency_raw(value):
    if type(value) is not dict or set(value) != {'sha256', 'rawBase64'}:
        raise ValueError('Missing complete dependency input bytes.')
    raw = base64.b64decode(value['rawBase64'], validate=True)
    if hashlib.sha256(raw).hexdigest() != value['sha256']:
        raise ValueError('Dependency input digest differs.')
    return raw


def dependency_lock_inventory(raw):
    """Accept the existing exact, hash-locked requirements format only."""
    rows = []; seen = set(); current = None
    for line in raw.decode('utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        line = line.removesuffix('\\').rstrip()
        if line.startswith('--hash='):
            if current is None or re.fullmatch(r'--hash=sha256:[0-9a-f]{64}', line) is None or line[14:] in current['hashes']:
                raise ValueError('Invalid or duplicate dependency hash.')
            current['hashes'].append(line[14:]); continue
        match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[([A-Za-z0-9_,.-]+)\])?==([^\s;]+)', line)
        if match is None:
            raise ValueError('Unsupported dependency lock declaration.')
        name, extras, version = match.groups(); name = re.sub(r'[-_.]+', '-', name).lower()
        selected = sorted((extras or '').split(',')) if extras else []
        if name in seen or len(selected) != len(set(selected)):
            raise ValueError('Duplicate dependency coordinate or extra.')
        seen.add(name); current = dict(name=name, version=version, extras=selected, hashes=[]); rows.append(current)
    if not rows or any(not row['hashes'] for row in rows):
        raise ValueError('Incomplete dependency lock inventory.')
    return rows


def dependency_worker_inventory(raw):
    """Retain every package/snapshot key from the source-owned pnpm lock."""
    result = {'packages': [], 'snapshots': []}; section = None
    for line in raw.decode('utf-8').splitlines():
        if line in ('---', '...'):
            section = None
        elif re.fullmatch(r'[A-Za-z][A-Za-z0-9]*:', line):
            section = line[:-1]
        elif line and not line.startswith((' ', '#')):
            section = None
        elif section in result and re.match(r'^  \S', line):
            match = re.fullmatch(r'  (.+):(?: \{\})?', line)
            if match is None: raise ValueError('Unsupported Worker dependency row.')
            key = match[1]
            if key.startswith("'"):
                if re.fullmatch(r"'(?:[^']|'')*'",key) is None: raise ValueError('Invalid Worker key quoting.')
                key = key[1:-1].replace("''", "'")
            elif key.startswith('"'):
                key = _parse_strict_json(key.encode('utf-8'))
            elif any(character.isspace() or character in "'\"" for character in key):
                raise ValueError('Invalid unquoted Worker key.')
            if (type(key) is not str or not key or key in result[section] or any(character.isspace() or
                    character in '\\:?#[]{}' for character in key)):
                raise ValueError('Duplicate or unsafe Worker dependency identity.')
            base = key.split('(',1)[0]
            if re.fullmatch(r'(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*@[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?',base) is None:
                raise ValueError('Unsupported nonregistry Worker identity.')
            suffix = key[len(base):]; depth = 0
            for character in suffix:
                if character == '(':
                    depth += 1
                elif character == ')':
                    depth -= 1
                    if depth < 0: raise ValueError('Invalid Worker peer suffix.')
                elif depth == 0 or character not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@_+./=-':
                    raise ValueError('Unsupported Worker peer suffix.')
            if depth != 0 or suffix and not suffix.endswith(')') or '/../' in key or '/./' in key:
                raise ValueError('Invalid Worker peer suffix or path.')
            result[section].append(key)
    if any(not values for values in result.values()):
        raise ValueError('Incomplete Worker lock inventory.')
    return result


def dependency_metadata_requirements(inputs):
    """Re-evaluate all observed metadata using public packaging semantics."""
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
    installed = inputs['installed']
    if type(installed) is not dict or set(installed) != {'python', 'prefix', 'roots', 'environment', 'metadata'}:
        raise ValueError('Missing installed environment observation.')
    roots = installed['roots']; environment = installed['environment']; metadata = installed['metadata']
    executable = Path(installed['python'])
    expected_prefix = executable.parent.parent if executable.parent.name.lower() in ('scripts', 'bin') else executable.parent
    marker_names = {'implementation_name', 'implementation_version', 'os_name', 'platform_machine',
        'platform_release', 'platform_system', 'platform_version', 'python_full_version',
        'platform_python_implementation', 'python_version', 'sys_platform'}
    if (not executable.is_absolute() or installed['prefix'] != str(expected_prefix)
            or type(roots) is not list or not roots or len(roots) != len(set(roots))
            or any(not Path(root).is_absolute() or not Path(root).is_relative_to(Path(installed['prefix'])) for root in roots)
            or type(environment) is not dict or set(environment) != marker_names
            or any(type(value) is not str or not value for value in environment.values())
            or type(metadata) is not list or not metadata):
        raise ValueError('Incomplete environment inventory or marker context.')
    expected = dependency_lock_inventory(_dependency_raw(inputs['locks']['requirements-dev.lock']))
    pins = {row['name']: row['version'] for row in expected}; extras = {row['name']: row['extras'] for row in expected}
    messages = {}; inventory = []; paths = set()
    for row in metadata:
        if type(row) is not dict or set(row) != {'path', 'sha256', 'rawBase64'}:
            raise ValueError('Malformed installed metadata identity.')
        path = Path(row['path'])
        if (not path.is_absolute() or str(path).casefold() in paths or path.name != 'METADATA'
                or path.parent.suffix != '.dist-info' or str(path.parent.parent) not in roots):
            raise ValueError('Unallocated or duplicate metadata path.')
        paths.add(str(path).casefold()); message = BytesParser().parsebytes(_dependency_raw({key: row[key] for key in ('sha256', 'rawBase64')}))
        if len(message.get_all('Name', [])) != 1 or len(message.get_all('Version', [])) != 1 or len(message.get_all('Requires-Python', [])) > 1:
            raise ValueError('Missing or duplicate metadata fields.')
        name = re.sub(r'[-_.]+', '-', message['Name']).lower(); version = message['Version']
        if name in messages or pins.get(name) != version:
            raise ValueError('Duplicate, extra or substituted installed distribution.')
        if not SpecifierSet(message.get('Requires-Python', '')).contains(environment['python_full_version'], prereleases=False):
            raise ValueError('Installed Requires-Python is incompatible.')
        provided = {re.sub(r'[-_.]+', '-', value).lower() for value in message.get_all('Provides-Extra', [])}
        if not set(extras[name]) <= provided:
            raise ValueError('Selected installed extra is not provided.')
        messages[name] = message; inventory.append(dict(name=name, version=version))
    if set(messages) != set(pins): raise ValueError('Installed inventory omits locked distributions.')
    observations = []
    for name, message in sorted(messages.items()):
        for raw in message.get_all('Requires-Dist', []):
            requirement = Requirement(raw)
            if requirement.url is not None: raise ValueError('Direct dependency URL refused.')
            active = requirement.marker is None or any(requirement.marker.evaluate({**environment, 'extra': extra}) for extra in ('', *extras[name]))
            dependency = re.sub(r'[-_.]+', '-', requirement.name).lower()
            if active and (dependency not in pins or not requirement.specifier.contains(Version(pins[dependency]), prereleases=False)
                    or not set(requirement.extras) <= set(extras[dependency])):
                raise ValueError('Installed dependency requirement or extra is unsatisfied.')
            observations.append(dict(package=name, requirement=raw, active=active,
                dependency=dependency, version=pins.get(dependency) if active else None))
    return dict(inventory=sorted(inventory, key=lambda row: row['name']), requirements=observations)


def dependency_evidence_inventories(inputs, consistency):
    result = {}
    for scope, filename in (('runtime_lock', 'requirements.lock'), ('development_lock', 'requirements-dev.lock')):
        result[scope] = sorted((dict(name=row['name'], version=row['version'])
            for row in dependency_lock_inventory(_dependency_raw(inputs['locks'][filename]))), key=lambda row: row['name'])
    result['installed_environment'] = consistency['inventory']
    result['worker'] = dependency_worker_inventory(_dependency_raw(inputs['locks']['cloudflare/roster_viewer/pnpm-lock.yaml']))
    return result


def validate_dependency_gate_evidence(name, source, read_bytes, binding):
    inputs = _parse_strict_json(read_bytes('dependency-inputs.json'))
    observations = _parse_strict_json(read_bytes('dependency-observations.json'))
    if (type(binding) is not dict or set(binding) != {'source', 'runtimeManifestSha256', 'python', 'worker', 'basePython', 'toolchain', 'targetPythonRoot', 'integrityCommand', 'securityEvidenceRoot'}
            or not binding['source'] or re.fullmatch('[0-9a-f]{64}', binding['runtimeManifestSha256']) is None
            or not Path(binding['python']).is_absolute()
            or type(inputs) is not dict or set(inputs) != {'schemaVersion', 'binding', 'locks', 'installed', 'workerInputs'}
            or type(inputs['schemaVersion']) is not int or inputs['schemaVersion'] != 1 or inputs['binding'] != binding
            or type(observations) is not dict or set(observations) != {'schemaVersion', 'binding', 'inputsSha256', 'after', 'scopes', 'consistency', 'inventories', 'auditPlan', 'command', 'exitCode', 'stdoutSha256', 'stderrSha256', 'scopeCaptureSha256', 'observationFailure'}
            or type(observations['schemaVersion']) is not int or observations['schemaVersion'] != 1
            or observations['binding'] != binding or observations['observationFailure'] is not None or observations['inputsSha256'] != hashlib.sha256(read_bytes('dependency-inputs.json')).hexdigest()
            or observations['after'] != inputs['installed'] or inputs['installed']['python'] != binding['python']):
        raise ValueError('Dependency gate binding or observed environment changed.')
    names = ('requirements.lock', 'requirements-dev.lock', 'cloudflare/roster_viewer/pnpm-lock.yaml')
    if type(inputs['locks']) is not dict or set(inputs['locks']) != set(names): raise ValueError('Missing dependency scope inputs.')
    for filename in names:
        if _dependency_raw(inputs['locks'][filename]) != (source / filename).read_bytes():
            raise ValueError('Dependency input differs from bound source.')
    worker_names = ('cloudflare/roster_viewer/package.json', 'cloudflare/roster_viewer/pnpm-workspace.yaml')
    if type(inputs['workerInputs']) is not dict or set(inputs['workerInputs']) != set(worker_names):
        raise ValueError('Missing complete Worker configuration inputs.')
    for filename in worker_names:
        if _dependency_raw(inputs['workerInputs'][filename]) != (source / filename).read_bytes():
            raise ValueError('Worker configuration differs from bound source.')
    consistency = dependency_metadata_requirements(inputs)
    if observations['consistency'] != consistency: raise ValueError('Dependency consistency observations disagree with metadata.')
    inventories = dependency_evidence_inventories(inputs, consistency)
    from scripts.pipfree_verification import validate_integrity_report, python_union_plan
    if observations['auditPlan'] != python_union_plan(inventories):
        raise ValueError('The complete three-scope official OSV allocation differs.')
    command = (binding['integrityCommand'] if name == 'dependency_integrity'
        else [binding['python'], '-X', 'utf8', 'scripts/run_security_checks.py'])
    if (observations['inventories'] != inventories or observations['command'] != command
            or type(observations['exitCode']) is not int or observations['exitCode'] != 0
            or observations['stdoutSha256'] != hashlib.sha256(read_bytes('stdout.txt')).hexdigest()
            or observations['stderrSha256'] != hashlib.sha256(read_bytes('stderr.txt')).hexdigest()):
        raise ValueError('Dependency command, raw output or complete inventories differ.')
    if name == 'dependency_integrity':
        if observations['scopes'] != [] or observations['scopeCaptureSha256'] is not None:
            raise ValueError('Unexpected audit scope substitution.')
        report = _parse_strict_json(read_bytes('toolchain-verification/report.json'))
        installed_proof = _parse_strict_json(read_bytes('toolchain-verification/inventory.json'))
        actual = validate_integrity_report(report, installed_proof, binding,
            inventory_bytes=read_bytes('toolchain-verification/inventory.json'), source=source)
        from scripts.official_osv_retained import validate_integrity_capture
        validate_integrity_capture(source,read_bytes,binding,inputs,inventories,consistency,report,installed_proof)
        if _parse_strict_json(read_bytes('stdout.txt')) != report:
            raise ValueError('The actual metadata command output differs from its retained report.')
        expected = inventories['installed_environment']
        projected = sorted((dict(name=row['name'],version=row['version']) for row in actual),key=lambda row:row['name'])
        if projected != expected: raise ValueError('Qualified and independent metadata inventories differ.')
        return
    from scripts.official_osv_retained import validate_security_capture, validate_scope_observations, validate_security_stdout
    policy = _parse_strict_json((source/'scripts/toolchain_policy.json').read_bytes())
    if policy.get('adoption') != 'ADOPTED':
        raise ValueError('General security success requires source-owned replacement adoption.')
    scope_raw = read_bytes('dependency-scopes.json')
    if observations['scopeCaptureSha256'] != hashlib.sha256(scope_raw).hexdigest():
        raise ValueError('Original audit scope capture differs.')
    capture = validate_security_capture(source,read_bytes,binding,inputs,inventories,consistency)
    scopes = _parse_strict_json(scope_raw)
    results = validate_scope_observations(source,read_bytes,binding,inputs,scopes,capture)
    if observations['scopes'] != scopes['scopes']:
        raise ValueError('Audit observations differ from original captured scopes.')
    validate_security_stdout(read_bytes('stdout.txt'),results)


def validate_general_gate_contents(name, source, read_bytes, *, dependency_binding=None, execution_binding=None):
    """The caller binds the exact bytes; both retention paths use this validator."""
    if name in ('security_gates', 'dependency_integrity'):
        validate_dependency_gate_evidence(name, source, read_bytes, dependency_binding)
    elif name=='automated_test_suite':
        raw=read_bytes('full-pytest.xml')
        identities=validate_general_junit(raw, _parse_strict_json(read_bytes('full-pytest-accounting.json')))
        required={(node.split('::')[0][:-3].replace('/','.'),node.split('::')[1]) for node in required_service_node_ids(source)}
        required.update(interface_sound_pytest_ids(source))
        if not required<=set(identities):raise ValueError('Full pytest lacks allocated service cases.')
        suite=_junit_root(raw)[0]
        if any(case.find('skipped') is not None for case in suite.findall('testcase')
                if (case.get('classname'),case.get('name')) in required):raise ValueError('Allocated service case skipped.')
        from scripts.compiler_control_protocol import validate_junit
        validate_junit(raw,source,execution_binding)
    elif name == 'cloudflare_gateway_tests':
        validate_interface_sound_deno(read_bytes('cloudflare-gateway.xml'), source)
    elif name == 'verify_nicegui_ui':
        validate_interface_sound_ui(_parse_strict_json(read_bytes('interface-sound.json')), source)
    elif name in ('verify_runtime_performance','verify_nicegui_write_pipeline','verify_nicegui_partial_backup','verify_unified_guest_ui'):
        filename='runtime-performance-report.json' if name=='verify_runtime_performance' else 'verification.json' if name=='verify_unified_guest_ui' else 'report.json'
        value=_parse_strict_json(read_bytes(filename))
        if type(value) is not dict or value.get('status')!='pass':raise ValueError('Unsuccessful gate report.')
        if name=='verify_runtime_performance':
            fields=general_report_obligations(name,source);metrics=value.get('metrics')
            if (type(metrics) is not dict or set(metrics)!=set(fields) or value.get('failures')!=[]
                    or any(type(v) is not int or v<0 for v in metrics.values())):raise ValueError('Missing or malformed runtime metrics.')
        elif name!='verify_unified_guest_ui':
            if value.get('completed')!=general_report_obligations(name,source) or value.get('browserErrors')!=[]:
                raise ValueError('Missing write journey observations.')
INTERFACE_SOUND_SOURCES = (
    'nicegui_app/assets/interface_sound.js', 'nicegui_app/assets/interface_sound_test.js',
    'nicegui_app/assets/browser_audio_preferences.js', 'nicegui_app/assets/browser_audio_preferences_test.js',
    'cloudflare/roster_viewer/worker_gateway_test.js', 'nicegui_app/ui/sound.py',
    'nicegui_app/ui/preferences.py', 'nicegui_app/ui/theme.py', 'nicegui_app/ui/shell.py',
    'nicegui_app/ui/music.py', 'nicegui_app/ui/member_surface.py', 'nicegui_app/ui/page_shared.py',
    'nicegui_app/ui/member_profile_settings.py', 'nicegui_app/ui/profile_setting_attempt.py',
    'nicegui_app/ui/availability_form.py', 'nicegui_app/ui/availability_form.js',
    'nicegui_app/ui/member_live.js', 'nicegui_app/ui/page_routes/member_help.py',
    'nicegui_app/ui/page_routes/member_security.py', 'nicegui_app/main.py',
    'tests/test_interface_sound.py', 'tests/test_browser_audio_preferences.py',
    'tests/test_interface_sound_offline.py', 'tests/test_member_profile_settings_ui_offline.py',
    'tests/availability_form_contract.mjs', 'scripts/verify_nicegui_ui.py',
    'scripts/verify_questionnaire_release.py', 'scripts/verify_release_candidate.py',
    'scripts/verification_profile.py', 'nicegui_app/release_gates.py',
    'scripts/mobile_evidence_collector.py', 'scripts/verify_availability_collection.py',
    'scripts/availability_collection_fixture.py', 'scripts/verification_backup_policy.py',
    'scripts/verify_semantic_icon_motion.py',
)
INTERFACE_SOUND_HELP_STEPS = (
    ('help-default-off', None), ('help-sound-settings', None),
    ('help-enable', None), ('help-keyboard-sample', 'success'),
    ('help-zero-volume', None), ('help-restore-volume', None), ('help-mute', None),
    ('help-return-from-settings', None),
    ('help-language-0', None), ('help-language-1', None), ('help-native-reload', None),
    ('help-return-home', None), ('help-return-muted', None),
)
INTERFACE_SOUND_FORM_STEPS = {
    'F02': (('form-default-off', None), ('form-help-navigation', None), ('form-sound-settings', None),
        ('form-help-enable', None), ('form-enabled-navigation', None)),
    'F03': (('applied-correction', 'success'),),
    'F04': (('persisted-correction', 'success'), ('correction-reload', None)),
    'F05': (('none-available-applied', 'success'),),
    'F06': (('invalid-first-year', None), ('invalid-days', None), ('invalid-reason', None),
        ('invalid-length', None), ('first-applied-response', 'success')),
    'F07': (('competing-muted', None), ('stale-rejected', 'error'), ('stale-context-read', None),
        ('explicit-correction', 'success')),
    'F08': (('rollback-rejected', 'error'), ('committed-backup-pending', 'warning'),
        ('pending-receipt-lookup', None), ('held-commit-newer-input', 'success'),
        ('held-context-read', None), ('lost-response-unknown', None), ('recovered-receipt-lookup', None)),
    'F10': (('application-pending', 'submitted'), ('historical-pending-lookup', None), ('applied-state-reload', None)),
}


def validate_interface_sound_journey(value, source, *, engine, profile, actor, case=None, receipts=(), membership_id=None, collection_id=None, _local_profile=None):
    return _validate_interface_sound_journey(value,interface_sound_bindings(source),engine=engine,profile=profile,
        actor=actor,case=case,receipts=receipts,membership_id=membership_id,collection_id=collection_id,
        _local_profile=_local_profile,_source=source)


def _validate_interface_sound_journey(value, bindings, *, engine, profile, actor, case=None, receipts=(), membership_id=None, collection_id=None, _local_profile=None, _source=None):
    """Scheduling observations, causally correlated with separately verified receipts."""
    from scripts.verification_backup_policy import BACKUP_PROJECTION_KEYS, valid_command_backup
    local_pending = value.get('observationKind') == 'local-webkit-capability-pending-not-sound-pass'
    extra = {'localReleaseProfile','localCapabilityBindings'} if local_pending else set()
    _evidence_keys(value, {'schemaVersion','observationKind','sourceBindings','engine','profile','actor','steps'} | extra)
    if local_pending:
        from scripts.local_audio_evidence import KIND, bindings as capability_bindings
        from scripts.local_release_evidence import LocalReleaseProfile
        if (type(_local_profile) is not LocalReleaseProfile or engine != 'webkit'
                or value['localReleaseProfile'] != _local_profile.document()
                or value['localCapabilityBindings'] != capability_bindings(_source)):
            raise ValueError('Unallocated local audio capability exception.')
    if (type(value['schemaVersion']) is not int or value['schemaVersion'] != 1
            or value['observationKind'] != (KIND if local_pending else 'web-audio-scheduling-not-listening')
            or value['sourceBindings'] != bindings
            or value['engine'] != engine or engine not in ('chromium','webkit')
            or value['profile'] != profile or value['actor'] != actor or type(actor) is not str or not actor):
        raise ValueError('Invalid sound journey binding.')
    allocation = INTERFACE_SOUND_HELP_STEPS if case is None else INTERFACE_SOUND_FORM_STEPS.get(case)
    rows=value['steps']
    if allocation is None or type(rows) is not list or len(rows)!=len(allocation):
        raise ValueError('Missing sound journey subproofs.')
    documents={}; seen_documents=set(); initial_volume=None; commands=set()
    for position,(row,(name,cue)) in enumerate(zip(rows,allocation)):
        human = local_pending and 'humanRequired' in row
        _evidence_keys(row, {'name','actorContext','before','after','control','receipt','sequence'} | ({'humanRequired'} if human else set()))
        event_cue = cue
        if human:
            from scripts.local_audio_evidence import validate_pending_step
            validate_pending_step(row, cue, engine=engine, selected=_local_profile, source=_source)
            event_cue = None
        context='competing' if name=='competing-muted' else 'member'
        if (row['name']!=name or row['actorContext']!=context
                or type(row['sequence']) is not int or row['sequence']!=position+1):
            raise ValueError('Wrong sound step identity or actor.')
        for state in (row['before'],row['after']):
            _evidence_keys(state, {'documentId','path','visible','runtime','enabled','volume','kinds','profile'})
            if (type(state['documentId']) is not str or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',state['documentId'])
                    or state['visible'] is not True or type(state['runtime']) is not bool
                    or type(state['enabled']) is not bool or type(state['volume']) not in (int,float)
                    or not math.isfinite(state['volume']) or not 0<=state['volume']<=1
                    or type(state['path']) is not str
                    or type(state['kinds']) is not list or any(kind not in ('success','submitted','error','warning') for kind in state['kinds'])):
                raise ValueError('Invalid sound document observation.')
            p=state['profile'];_evidence_keys(p,{'language','theme','reducedMotion','forcedColors','fontSize','reducedViewport'})
            variant=profile.rsplit(':',1)[-1] if case is None else ('english' if ':en:' in profile else 'default')
            if (p['language'] not in ('en','zh-Hant-HK') or p['theme'] not in ('light','dark')
                    or type(p['reducedMotion']) is not bool or type(p['forcedColors']) is not bool
                    or type(p['reducedViewport']) is not bool or p['reducedViewport'] is not (variant=='keyboard-proxy')
                    or type(p['fontSize']) not in (int,float) or not math.isfinite(p['fontSize'])
                    or p['fontSize']<(32 if variant=='text200' else 1)):
                raise ValueError('Missing sound action profile.')
            language=('en' if variant=='english' else 'zh-Hant-HK')
            if name=='help-language-0' and state is row['after']:language='zh-Hant-HK' if language=='en' else 'en'
            if name=='help-language-1' and state is row['before']:language='zh-Hant-HK' if language=='en' else 'en'
            if (p['language']!=language or p['theme']!=('dark' if variant=='dark' else 'light')
                    or p['forcedColors'] is not (variant=='forced')
                    or p['reducedMotion'] is not (True if case is not None else variant=='reduced')):
                raise ValueError('Sound profile differs from allocated context.')
        before,after=row['before'],row['after']
        help_path, settings = '/members/help', '/members/security'
        if case is None:
            before_path = after_path = help_path
            if name == 'help-sound-settings':
                after_path = settings
            elif name in ('help-enable','help-keyboard-sample','help-zero-volume','help-restore-volume','help-mute'):
                before_path = after_path = settings
            elif name == 'help-return-from-settings':
                before_path = settings
            elif name == 'help-return-home':
                after_path = '/members'
            elif name == 'help-return-muted':
                before_path = '/members'
        else:
            if type(collection_id) is not str or type(membership_id) is not str or not collection_id or not membership_id:
                raise ValueError('Missing independently bound questionnaire scope.')
            form='/members/availability-collections/'+collection_id
            before_path = after_path = form
            if name == 'form-help-navigation':
                after_path = help_path
            elif name == 'form-sound-settings':
                before_path, after_path = help_path, settings
            elif name == 'form-help-enable':
                before_path = after_path = settings
            elif name == 'form-enabled-navigation':
                before_path = settings
        if before['path']!=before_path or after['path']!=after_path:
            raise ValueError('Sound observation escaped its allocated route.')
        if name in ('help-default-off','form-default-off') and (before['kinds'] or after['kinds'] or before['enabled'] is not False):
            raise ValueError('Initial arrival must be muted and silent.')
        new_document=before_path!=after_path or name in ('correction-reload','applied-state-reload',
            'help-language-0','help-language-1','help-native-reload')
        if new_document:
            if before['documentId']==after['documentId'] or after['documentId'] in seen_documents or after['kinds']!=[]:
                raise ValueError('Missing sound document transition or silent startup.')
        elif (before['documentId']!=after['documentId'] or after['kinds']!=before['kinds']+([] if event_cue is None else [event_cue])):
            raise ValueError('Missing, duplicated or substituted scheduling event.')
        last=documents.get(context)
        if last is not None and before['documentId']==last['documentId'] and before['kinds']!=last['kinds']:
            raise ValueError('Sound event buffer was reset or lost.')
        # Every change of document must be allocated, including a new competing context.
        if last is not None and before['documentId']!=last['documentId']:
            raise ValueError('Unobserved sound document transition.')
        documents[context]=after
        seen_documents.update((before['documentId'],after['documentId']))
        if initial_volume is None:initial_volume=before['volume']
        if case is None:
            expected_enabled=name in ('help-enable','help-keyboard-sample','help-zero-volume','help-restore-volume')
            volume=0 if name=='help-zero-volume' else initial_volume
        else:
            expected_enabled=name not in ('form-default-off','form-help-navigation','form-sound-settings','competing-muted')
            volume=initial_volume
        if (after['enabled'] is not expected_enabled or after['volume']!=volume
                or expected_enabled and after['runtime'] is not True or not initial_volume>0):
            raise ValueError('False sound preference or runtime state.')
        control=row['control']
        _evidence_keys(control,{'kind','focused','unobscured','sampleDisabled'})
        links=('form-help-navigation','form-sound-settings','help-sound-settings','help-return-home','help-return-muted')
        kind='range' if name in ('help-zero-volume','help-restore-volume') else 'link' if name in links else 'button'
        observation=name in ('help-default-off','help-return-from-settings','help-native-reload','form-default-off','form-enabled-navigation',
            'correction-reload','applied-state-reload')
        if (control['kind']!=('observation' if observation else kind)
                or any(control[k] is not (None if observation else True) for k in ('focused','unobscured'))
                or control['sampleDisabled'] is not ((not expected_enabled or volume==0) if case is None and after_path==settings else None)):
            raise ValueError('Missing real sound control observation.')
        ref=row['receipt']
        if cue is not None and name!='help-keyboard-sample' or name in ('pending-receipt-lookup','recovered-receipt-lookup','historical-pending-lookup','lost-response-unknown'):
            _evidence_keys(ref,{'commandId','operation','outcome','revision','backup','applicationStatus','personId','membershipId','collectionId','commandBackup'})
            if (type(ref['commandId']) is not str or not re.fullmatch(r'availability-response:[a-f0-9-]{36}',ref['commandId'])
                    or ref['operation']!='availability_response_submitted' or ref['personId']!=actor
                    or ref['membershipId']!=membership_id or ref['collectionId']!=collection_id):
                raise ValueError('Invalid sound receipt identity.')
            if cue is not None:
                if ref['commandId'] in commands:raise ValueError('Duplicate sound mutation command.')
                commands.add(ref['commandId'])
            if name=='lost-response-unknown':
                if (ref['outcome']!='unknown' or type(ref['revision']) is not int or ref['revision']<1
                        or ref['backup'] is not None or ref['applicationStatus'] is not None or ref['commandBackup'] is not None):
                    raise ValueError('Unknown UI outcome must retain only its captured command and observed revision.')
            elif cue=='error':
                if ref['outcome']!='not_committed' or any(ref[k] is not None for k in ('revision','backup','applicationStatus','commandBackup')):
                    raise ValueError('Unconfirmed rejection presented as sound evidence.')
            else:
                if (ref['outcome']!='committed' or type(ref['revision']) is not int or ref['revision']<1
                        or ref['backup'] not in ('verified','pending','not_required') or ref['applicationStatus'] not in ('applied','pending')):
                    raise ValueError('Invalid committed sound receipt.')
                _evidence_keys(ref['commandBackup'],BACKUP_PROJECTION_KEYS)
                if (not valid_command_backup(ref['commandBackup'],allow_pending=True)
                        or ref['commandBackup']['backupStatus']!=ref['backup']):
                    raise ValueError('Sound receipt has no frozen command backup disposition.')
                if cue=='warning' and ref['backup']!='pending' or cue in ('success','submitted') and ref['backup'] not in ('verified','not_required'):
                    raise ValueError('Sound conceals backup outcome.')
                if cue=='submitted' and ref['applicationStatus']!='pending' or cue=='success' and ref['applicationStatus']!='applied':
                    raise ValueError('Sound conceals application outcome.')
                matches=[r for r in receipts if r.get('soundCase')==case and r.get('soundStep')==name and
                    all(type(r.get(k)) is type(ref[k]) and r.get(k)==ref[k] for k in ('commandId','revision','backup','applicationStatus','personId','membershipId','collectionId','commandBackup'))]
                if len(matches)!=1:
                    raise ValueError('Sound receipt has no separately verified service proof.')
        elif ref is not None:raise ValueError('Unallocated sound receipt.')
    named={r['name']:r for r in rows}
    if local_pending and not any('humanRequired' in row for row in rows):
        raise ValueError('Local sound exception has no allocated pending step.')
    if case=='F08':
        if named['pending-receipt-lookup']['receipt']!=named['committed-backup-pending']['receipt']:
            raise ValueError('Pending lookup changed original command evidence.')
        lost=named['lost-response-unknown']['receipt'];recovered=named['recovered-receipt-lookup']['receipt']
        if any(lost[k]!=recovered[k] for k in ('commandId','revision','personId','membershipId','collectionId')):
            raise ValueError('Recovery did not preserve the lost original command.')
    if case=='F10' and named['historical-pending-lookup']['receipt']!=named['application-pending']['receipt']:
        raise ValueError('Historical lookup changed the original pending receipt.')
    return True


def validate_interface_sound_form_cohort(report, source, *, _local_profile=None):
    """Bind all eight executed profiles to retained activation and receipt identities."""
    bindings=interface_sound_bindings(source)
    expected={(e,l,v) for e in ('chromium','webkit') for l in ('zh-HK','en') for v in ('390x844','1280x900')}
    cohorts=report.get('soundCohorts')
    if type(cohorts) is not list or len(cohorts)!=8:raise ValueError('Missing sound cohorts.')
    covered=set();people=set()
    order=['F02','F06','F03','F04','F05','F07','F08','F10']
    for cohort in cohorts:
        _evidence_keys(cohort,{'engine','locale','viewport','personId','membershipId','collectionId','caseOrder'})
        key=tuple(cohort[k] for k in ('engine','locale','viewport'))
        if key not in expected or key in covered or cohort['caseOrder']!=order or cohort['personId'] in people:
            raise ValueError('Duplicate, missing or reordered sound cohort.')
        covered.add(key);people.add(cohort['personId'])
        cases=[r for r in report['cases'] if tuple(r[k] for k in ('engine','locale','viewport'))==key]
        f02=[r for r in cases if r['case']=='F02']
        if len(f02)!=1 or any(f02[0].get('proof',{}).get(k)!=cohort[k] for k in ('personId','membershipId','collectionId')):
            raise ValueError('Sound actor differs from actual activation readback.')
        receipts=[r for r in report.get('receiptProof',[]) if tuple(r.get(k) for k in ('engine','locale','viewport'))==key]
        last={};seen=set();commands=set()
        for case in order:
            selected=[r for r in cases if r['case']==case]
            if len(selected)!=1:raise ValueError('Incomplete sound case.')
            proof=selected[0]['proof']['soundProof']
            is_pending=proof.get('observationKind')=='local-webkit-capability-pending-not-sound-pass'
            if selected[0].get('status')!=('HUMAN_REQUIRED_PENDING' if is_pending and _local_profile is not None else 'PASS'):
                raise ValueError('Incomplete sound case or disguised human requirement.')
            _validate_interface_sound_journey(proof,bindings,engine=key[0],profile=':'.join(key),actor=cohort['personId'],
                case=case,receipts=receipts,membership_id=cohort['membershipId'],collection_id=cohort['collectionId'],
                _local_profile=_local_profile,_source=source)
            for row in proof['steps']:
                context=row['actorContext'];before,after=row['before'],row['after']
                if context in last and (before['documentId']!=last[context]['documentId'] or before['kinds']!=last[context]['kinds']):
                    raise ValueError('Cumulative sound history broke between cases.')
                if after['documentId']!=before['documentId'] and after['documentId'] in seen:
                    raise ValueError('Disposed sound document was reused.')
                last[context]=after;seen.update((before['documentId'],after['documentId']))
                cue=dict(INTERFACE_SOUND_FORM_STEPS[case])[row['name']]
                if cue and row['receipt']:
                    identity=row['receipt']['commandId']
                    if identity in commands:raise ValueError('Duplicate cohort mutation identity.')
                    commands.add(identity)
    return True
INTERFACE_SOUND_UI_STEPS = (
    'default-off', 'toolbar-enable-silent', 'toolbar-mute-silent', 'reload-muted',
    'settings-disabled', 'settings-enable-silent', 'keyboard-sample', 'settings-mute', 'return-muted',
)
INTERFACE_SOUND_ORIGINAL_PYTEST_CASES = (
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[valid]'),
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[negative]'),
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[above-maximum]'),
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[invalid-text]'),
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[nan]'),
    ('tests.test_interface_sound', 'test_audio_preferences_are_bounded[infinity]'),
    ('tests.test_interface_sound', 'test_interface_sound_is_semantic_action_feedback_independent_of_music'),
    ('tests.test_interface_sound', 'test_interface_sound_default_preserves_explicit_operator_choice[missing]'),
    ('tests.test_interface_sound', 'test_interface_sound_default_preserves_explicit_operator_choice[enabled]'),
    ('tests.test_interface_sound', 'test_interface_sound_default_preserves_explicit_operator_choice[muted]'),
    ('tests.test_interface_sound', 'test_interface_sound_default_preserves_explicit_operator_choice[string]'),
    ('tests.test_interface_sound', 'test_interface_sound_default_preserves_explicit_operator_choice[integer]'),
    ('tests.test_interface_sound', 'test_shell_updates_sound_silently_without_reloading_unfinished_forms'),
    ('tests.test_interface_sound', 'test_settings_provides_a_separate_accessible_sample_obeying_master_and_volume'),
    ('tests.test_interface_sound', 'test_receipt_cues_preserve_pending_replayed_and_unknown_outcomes'),
    ('tests.test_interface_sound', 'test_browser_verifier_uses_explicit_sample_after_silent_enable'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[empty]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[oversize]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[encoding]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[array]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[boolean-version]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_browser_preferences_are_ignored[unsupported-version]'),
    ('tests.test_browser_audio_preferences', 'test_browser_contract_allows_only_typed_audio_fields'),
    ('tests.test_browser_audio_preferences', 'test_cookie_wins_over_legacy_and_same_page_updates_do_not_read_stale_request'),
    ('tests.test_browser_audio_preferences', 'test_invalid_audio_write_is_rejected_before_storage[string-autoplay]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_audio_write_is_rejected_before_storage[integer-sound]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_audio_write_is_rejected_before_storage[boolean-volume]'),
    ('tests.test_browser_audio_preferences', 'test_invalid_audio_write_is_rejected_before_storage[nan-volume]'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_typed_scoped_preferences_keep_intent_and_do_not_transfer_accounts'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_corrupt_extra_untyped_and_unbound_preferences_fail_quiet'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_verified_owner_scope_is_opaque_and_guests_are_session_separated'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_semantics_do_not_claim_pending_application_is_applied_or_unknown_is_failure'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_family_has_short_gentle_envelopes_and_conservative_mix_headroom'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_nonfinite_levels_resolve_to_the_default'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_injected_factory_is_valid_classic_script_shape'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_events_are_document_bound_opaque_and_one_identity_across_cues'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_form_cue_requires_exact_captured_committed_receipt'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_form_confirmed_noncommit_unknown_denied_and_disposal_stay_distinct'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_component_plays_only_after_accepted_feedback_and_dom_update'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_no_global_click_sound_no_preview_on_enable_and_no_queue'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_known_session_cleanup_precedes_network_and_muting_precedes_persistence'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_existing_music_and_visual_feedback_are_independent'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_bilingual_controls_and_sample_allocation_are_source_bound'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_audio_transport_exceptions_cannot_escape_the_business_callback'),
    ('tests.test_interface_sound_offline.InterfaceSoundOffline', 'test_off_member_home_does_not_install_the_engine'),
)


def interface_sound_bindings(source):
    """Bind transitive sound proof inputs separately from command-entry hashes."""
    result = {}
    for name in INTERFACE_SOUND_SOURCES:
        path = source / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError('Sound proof source is not a physical admitted file.')
        result[name] = _evidence_hash(path)
    return result


def interface_sound_pytest_ids(source):
    """Read fixed names/explicit parameter IDs without importing application tests."""
    result = []
    for filename in ('test_interface_sound.py', 'test_browser_audio_preferences.py', 'test_interface_sound_offline.py'):
        tree = ast.parse((source / 'tests' / filename).read_text(encoding='utf-8'))
        classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        allowed = {'InterfaceSoundOffline', 'InterfaceSoundAcceptanceOffline', 'InterfaceSoundJourneyOffline'} if filename == 'test_interface_sound_offline.py' else set()
        if (len({node.name for node in classes}) != len(classes)
                or any(node.name not in allowed or node.decorator_list or node.keywords
                       or [ast.unparse(base) for base in node.bases] != ['unittest.TestCase'] for node in classes)):
            raise ValueError('Unsupported sound test class.')
        containers = [('', tree.body)] + [(node.name, node.body) for node in classes]
        declarations = set()
        file_cases = []
        for owner, body in containers:
            for node in body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith('test_'):
                    continue
                declarations.add(id(node))
                identities = [node.name]
                if node.decorator_list:
                    if len(node.decorator_list) != 1:
                        raise ValueError('Unsupported sound test decorator.')
                    call = node.decorator_list[0]
                    if (not isinstance(call, ast.Call) or ast.unparse(call.func) != 'pytest.mark.parametrize'
                            or len(call.args) != 2 or not isinstance(call.args[1], (ast.List, ast.Tuple))
                            or len(call.keywords) != 1 or call.keywords[0].arg != 'ids'):
                        raise ValueError('Sound parameters require explicit fixed identities.')
                    ids = ast.literal_eval(call.keywords[0].value)
                    if (type(ids) is not list or len(ids) != len(call.args[1].elts) or not ids
                            or any(type(item) is not str or not re.fullmatch('[a-z][a-z0-9-]*', item) for item in ids)
                            or len(set(ids)) != len(ids)):
                        raise ValueError('Invalid sound parameter identities.')
                    identities = [node.name + '[' + item + ']' for item in ids]
                classname = 'tests.' + filename[:-3] + ('.' + owner if owner else '')
                file_cases.extend((classname, name) for name in identities)
        if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test_')
               and id(node) not in declarations for node in ast.walk(tree)):
            raise ValueError('Nested sound test declarations are unsupported.')
        baseline = {row for row in INTERFACE_SOUND_ORIGINAL_PYTEST_CASES
                    if row[0].split('.')[1] == filename[:-3]}
        infrastructure = {'tests.test_interface_sound_offline.InterfaceSoundAcceptanceOffline',
            'tests.test_interface_sound_offline.InterfaceSoundJourneyOffline'}
        if (not file_cases or not baseline <= set(file_cases)
                or any(row not in baseline and row[0] not in infrastructure for row in file_cases)):
            raise ValueError('Sound test allocation changed.')
        result.extend(file_cases)
    if len(result) != len(set(result)):
        raise ValueError('Duplicate sound test identity.')
    return result


def _interface_sound_js_tokens(text):
    """Bounded declaration scanner, not a JavaScript parser or runtime check.

    Comments and quoted/regex/template contents cannot supply declarations.
    Simple template interpolation is opaque; nested templates are unsupported.
    Delimiter balance and token positions establish the supported top-level forms.
    """
    tokens = []; stack = []; pairs = {}; index = 0
    while index < len(text):
        char = text[index]
        if char.isspace(): index += 1; continue
        if text.startswith('//', index):
            end = text.find('\n', index + 2); index = len(text) if end < 0 else end + 1; continue
        if text.startswith('/*', index):
            end = text.find('*/', index + 2)
            if end < 0: raise ValueError('Unterminated JavaScript comment.')
            index = end + 2; continue
        start = index; kind = 'token'
        if char in ('\"', "'", '`'):
            quote = char; index += 1; kind = 'template' if quote == '`' else 'string'
            # Template substitutions are allowed only without embedded backticks;
            # their entire contents stay opaque to this declaration scanner.
            interpolation = 0
            while index < len(text):
                current = text[index]
                if current == '\\': index += 2; continue
                if quote == '`' and text.startswith('${', index): interpolation += 1; index += 2; continue
                if quote == '`' and interpolation and current == '}': interpolation -= 1
                if current == quote:
                    if interpolation: raise ValueError('Nested template syntax is unsupported.')
                    index += 1; break
                if quote != '`' and current in '\r\n': raise ValueError('Unterminated JavaScript string.')
                index += 1
            else: raise ValueError('Unterminated JavaScript literal.')
        elif char == '/' and (not tokens or tokens[-1][1] in ('(', '[', '{', '=', ':', ',', 'return', '!', '?', '=>', '&&', '||')):
            kind = 'regex'; index += 1; character_class = False
            while index < len(text):
                current = text[index]
                if current == '\\': index += 2; continue
                if current == '[': character_class = True
                elif current == ']': character_class = False
                elif current == '/' and not character_class:
                    index += 1
                    while index < len(text) and text[index].isalpha(): index += 1
                    break
                if current in '\r\n': raise ValueError('Unterminated JavaScript regex.')
                index += 1
            else: raise ValueError('Unterminated JavaScript regex.')
        elif char.isalpha() or char in '_$':
            index += 1
            while index < len(text) and (text[index].isalnum() or text[index] in '_$'): index += 1
            kind = 'identifier'
        elif text.startswith('=>', index) or text.startswith('&&', index) or text.startswith('||', index): index += 2
        else: index += 1
        value = text[start:index]; position = len(tokens)
        tokens.append((kind, value, len(stack)))
        if kind == 'token' and value in ('(', '[', '{'): stack.append((value, position))
        elif kind == 'token' and value in (')', ']', '}'):
            if not stack or stack[-1][0] != {')': '(', ']': '[', '}': '{'}[value]:
                raise ValueError('Unbalanced JavaScript declaration source.')
            _, opening = stack.pop(); pairs[opening] = position
    if stack: raise ValueError('Unclosed JavaScript declaration source.')
    return tokens, pairs


def interface_sound_deno_cases(source):
    tokens, pairs = _interface_sound_js_tokens((source / 'nicegui_app/assets/interface_sound_test.js').read_text(encoding='utf-8'))
    names = []; values = [token[1] for token in tokens]
    for index, (kind, value, depth) in enumerate(tokens):
        if kind == 'template' or kind == 'identifier' and value in ('globalThis', 'eval', 'Function'):
            raise ValueError('Computed sound registrations are unsupported.')
        if kind != 'identifier' or value != 'Deno': continue
        if (depth != 0 or index and values[index - 1] not in (';', '}')
                or values[index:index + 4] != ['Deno', '.', 'test', '(']):
            raise ValueError('Aliased or nested sound registration.')
        name_index = index + 4
        if (name_index >= len(tokens) or tokens[name_index][0] != 'string'
                or values[name_index][0] != "'" or '\\' in values[name_index]
                or not values[name_index][1:-1]):
            raise ValueError('Sound registration requires a literal name.')
        callback = name_index + 2
        if values[name_index + 1:name_index + 2] != [',']:
            raise ValueError('Unsupported sound registration arguments.')
        if values[callback:callback + 1] == ['async']: callback += 1
        if values[callback:callback + 4] != ['(', ')', '=>', '{']:
            raise ValueError('Unsupported sound registration callback.')
        end = pairs.get(callback + 3)
        if end is None or values[end + 1:end + 3] != [')', ';'] or pairs.get(index + 3) != end + 1:
            raise ValueError('Unsupported sound registration boundary.')
        names.append(values[name_index][1:-1])
    if len(names) != 18 or len(set(names)) != 18:
        raise ValueError('Unsupported or incomplete sound Deno declarations.')
    for filename, required in (
            ('cloudflare/roster_viewer/worker_gateway_test.js', ['import', "'../../nicegui_app/assets/browser_audio_preferences_test.js'", ';']),
            ('nicegui_app/assets/browser_audio_preferences_test.js', ['import', "'./interface_sound_test.js'", ';']),
            ('nicegui_app/assets/interface_sound_test.js', ['import', '{', 'createInterfaceSound', '}', 'from', "'./interface_sound.js'", ';'])):
        imports, _ = _interface_sound_js_tokens((source / filename).read_text(encoding='utf-8'))
        actual = []
        for index, (kind, value, depth) in enumerate(imports):
            if kind != 'identifier' or value != 'import': continue
            if depth != 0 or index and imports[index - 1][1] not in (';', '}'):
                raise ValueError('Unsupported import declaration.')
            end = next((n for n in range(index + 1, len(imports)) if imports[n][1:] == (';', 0)), None)
            if end is None: raise ValueError('Unterminated import declaration.')
            actual.append([token[1] for token in imports[index:end + 1]])
        if actual.count(required) != 1:
            raise ValueError('Sound contract import chain changed.')
    return names


def interface_sound_allocation(source):
    return dict(status='PREPARED_NOT_RUN', sourceBindings=interface_sound_bindings(source),
        pytestGate='automated_test_suite', pytestCases=[list(row) for row in interface_sound_pytest_ids(source)],
        denoGate='cloudflare_gateway_tests', denoOutput='cloudflare-gateway.xml',
        denoCases=interface_sound_deno_cases(source), uiGate='verify_nicegui_ui',
        uiOutput='interface-sound.json', uiSteps=list(INTERFACE_SOUND_UI_STEPS),
        componentGate='availability_component_contracts', componentControlCount=14,
        listeningStatus='NOT_RUN', crossBrowserSoundStatus='NOT_RUN',
        crossBrowserPreparation=dict(status='PREPARED_NOT_RUN',helpCells=28,
            helpSteps=[list(row) for row in INTERFACE_SOUND_HELP_STEPS],
            questionnaireSteps={key:[list(row) for row in rows] for key,rows in INTERFACE_SOUND_FORM_STEPS.items()},
            consumer='nicegui_app/release_gates.py:validate_interface_sound_journey'))


def validate_interface_sound_ui(value, source):
    _evidence_keys(value, {'schemaVersion', 'status', 'engine', 'browserVersion', 'observationKind', 'sourceBindings', 'observations'})
    if (type(value['schemaVersion']) is not int or value['schemaVersion'] != 1 or value['status'] != 'pass'
            or value['engine'] != 'chromium' or type(value['browserVersion']) is not str
            or not re.fullmatch(r'\d+(?:\.\d+)+', value['browserVersion'])
            or value['observationKind'] != 'web-audio-scheduling-not-listening'
            or value['sourceBindings'] != interface_sound_bindings(source)):
        raise ValueError('Invalid source-bound sound UI observation.')
    rows = value['observations']
    if type(rows) is not list or len(rows) != len(INTERFACE_SOUND_UI_STEPS):
        raise ValueError('Missing sound UI steps.')
    documents = []
    for index, (row, identity) in enumerate(zip(rows, INTERFACE_SOUND_UI_STEPS)):
        _evidence_keys(row, {'id', 'documentId', 'route', 'enabled', 'volume', 'kinds', 'sampleDisabled', 'sampleFocused'})
        settings = 4 <= index <= 7
        expected_enabled = index in (1, 5, 6)
        if (row['id'] != identity or type(row['documentId']) is not str
                or not re.fullmatch('[a-f0-9]{32}', row['documentId'])
                or row['route'] != ('/settings' if settings else '/')
                or type(row['enabled']) is not bool or row['enabled'] != expected_enabled
                or type(row['volume']) not in (int, float) or not math.isfinite(row['volume']) or not 0 < row['volume'] <= 1
                or row['volume'] != rows[0]['volume']
                or row['kinds'] != (['success'] if index in (6, 7) else [])
                or (row['sampleDisabled'] is not (not expected_enabled) if settings else row['sampleDisabled'] is not None)
                or row['sampleFocused'] is not (True if index == 6 else None)):
            raise ValueError('False or malformed sound UI observation.')
        documents.append(row['documentId'])
    if (documents[:3] != [documents[0]] * 3 or documents[4:8] != [documents[4]] * 4
            or len({documents[0], documents[3], documents[4], documents[8]}) != 4):
        raise ValueError('Sound observations do not match actual document transitions.')


def validate_interface_sound_deno(raw, source):
    """Deno JUnit is distinct from pytest: multiple suites, disabled counters."""
    root = _junit_root(raw)
    def number(node, name):
        raw_value = node.get(name)
        if type(raw_value) is not str or not re.fullmatch(r'0|[1-9][0-9]*', raw_value):
            raise ValueError('Malformed Deno counter.')
        return int(raw_value)
    def duration(node):
        raw_value = node.get('time')
        if type(raw_value) is not str or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', raw_value):
            raise ValueError('Missing Deno completion duration.')
        if not math.isfinite(float(raw_value)):
            raise ValueError('Invalid Deno duration.')
    if (root.tag != 'testsuites' or root.get('name') != 'deno test' or not len(root)
            or set(root.attrib) != {'name', 'tests', 'failures', 'errors', 'time'}):
        raise ValueError('Invalid Deno JUnit root.')
    duration(root)
    total = 0; suites = set(); sound = None
    for suite in root:
        suite_name = suite.get('name')
        if (suite.tag != 'testsuite' or not suite_name or suite_name in suites
                or set(suite.attrib) != {'name', 'tests', 'disabled', 'errors', 'failures'}):
            raise ValueError('Duplicate or unsupported Deno suite.')
        suites.add(suite_name); cases = list(suite); identities = set(); skipped = 0
        for case in cases:
            if (case.tag != 'testcase' or not case.get('name') or case.get('name') in identities
                    or case.get('classname') != suite_name
                    or any(child.tag != 'skipped' for child in case) or len(case) > 1):
                raise ValueError('Failed, duplicate or malformed Deno case.')
            required_attributes = {'name', 'classname', 'line', 'col'}
            if (set(case.attrib) not in (required_attributes, required_attributes | {'time'})
                    or not len(case) and 'time' not in case.attrib):
                raise ValueError('Unsupported Deno case attributes.')
            identities.add(case.get('name'))
            if len(case):
                if (len(case[0]) or not set(case[0].attrib) <= {'message', 'type'}):
                    raise ValueError('Unsupported Deno skipped result.')
                skipped += 1
            if 'time' in case.attrib:
                duration(case)
            if number(case, 'line') < 1 or number(case, 'col') < 1:
                raise ValueError('Missing Deno source location.')
        if (not cases or number(suite, 'tests') != len(cases) or number(suite, 'disabled') != skipped
                or number(suite, 'errors') != 0 or number(suite, 'failures') != 0):
            raise ValueError('Incomplete Deno suite counts.')
        total += len(cases)
        if suite_name == './nicegui_app/assets/interface_sound_test.js':
            sound = identities
            if skipped:
                raise ValueError('Sound Deno case skipped.')
    if (number(root, 'tests') != total or number(root, 'errors') != 0 or number(root, 'failures') != 0
            or './cloudflare/roster_viewer/worker_gateway_test.js' not in suites
            or sound != set(interface_sound_deno_cases(source))):
        raise ValueError('Missing complete sound/Worker Deno evidence.')


ACCEPTANCE_ALLOCATION_SOURCE_NAMES = (
    'scripts/verification_backup_policy.py',
    'scripts/verification_backup_fixtures.py',
    'scripts/verification_backup_fixture_origin.py',
    "scripts/mobile_evidence_collector.py", "scripts/mobile_verification_contract.py",
    "nicegui_app/ui/page_catalog.py", "scripts/release-gates.json",
    "scripts/verify_release_candidate.py", "nicegui_app/release_gates.py",
    "scripts/verify_questionnaire_release.py", "scripts/verification_profile.py",
    "scripts/verification_process.py", "scripts/verification_closure.py", "scripts/verify_availability_collection.py",
    "nicegui_app/ui/page_routes/member_availability_collection.py",
    "tests/availability_form_contract.mjs", "tests/fixtures/availability_response_vectors.json",
    "tests/test_availability_collection_contract.py", "tests/test_questionnaire_application_runtime.py",
    "tests/test_member_exchanges.py", "scripts/verify_nicegui_mobile.py",
    "tests/test_member_dated_availability.py",
    "tests/fixtures/viewer_loopback.mjs", "scripts/verify_public_roster_viewer.py",
    "scripts/verify_mixed_gateway_load.py",
    "nicegui_app/ui/acceptance_readiness.py",
    "docs/QUESTIONNAIRE_RELEASE_READINESS.md", "docs/ACCEPTANCE_EVIDENCE.md",
        "scripts/member_profile_settings_contract.py", "scripts/verify_member_profile_settings.py",
        "packages/roster_core/roster_core/member_profile_settings.py", "nicegui_app/services/member_profile_settings.py",
        "nicegui_app/persistence/member_profile_settings.py", "nicegui_app/ui/member_profile_settings.py",
        "nicegui_app/ui/profile_setting_attempt.py", "nicegui_app/contact.py",
        "migrations/baseline_versions/20261013_member_profile_settings.py",
        "tests/test_annual_data_contacts.py", "tests/test_member_year_classification.py",
        "nicegui_app/persistence/recovery_evidence.py",
        "packages/roster_core/roster_core/publication_notice.py",
        "nicegui_app/services/publication_notifications.py", "nicegui_app/persistence/publication_notices.py",
        "nicegui_app/persistence/models.py", "nicegui_app/persistence/publications.py",
        "nicegui_app/services/publication_workflow.py", "nicegui_app/services/member_notifications.py",
        "nicegui_app/ui/person_notice.py", "nicegui_app/ui/page_routes/member_notifications.py",
        "migrations/baseline_versions/20261020_publication_notices.py",
        "tests/test_publication_notifications.py", "tests/test_publication_notice_offline.py",
    'packages/roster_core/roster_core/notification_state.py',
    'nicegui_app/persistence/notification_state.py',
    'nicegui_app/services/member_notification_actions.py',
    'nicegui_app/services/member_request_actions.py',
    'migrations/baseline_versions/20261020_notification_state.py',
    'tests/test_notification_state_rules.py',
    'tests/test_notification_state_service.py',
    'tests/test_notification_state_evidence.py',
    'tests/test_member_notification_actions_offline.py',
    'tests/test_notification_inbox_component.py',
        'scripts/teacher_reader_acceptance.py',
        'scripts/teacher_reader_evidence.py', 'scripts/verify_teacher_reader.py',
        'scripts/teacher_reader_fixture_origin.py', 'tests/test_teacher_reader_evidence_stdlib.py',
        'scripts/verify_teacher_resource.py', 'scripts/teacher_resource_evidence.py', 'tests/test_teacher_resource_evidence.py',
        'scripts/internal_lifetime_contract.py', 'scripts/internal_lifetime_origin.py',
        'scripts/verify_internal_lifetime.py', 'tests/test_internal_lifetime_contract.py', 'tests/test_internal_resource_linkage.py',
        'tests/test_teacher_readers.py',
        'tests/test_teacher_readers_offline.py',
        'nicegui_app/teacher_reader_contract.py',
        'nicegui_app/persistence/teacher_readers.py',
        'nicegui_app/services/teacher_readers.py',
        'nicegui_app/services/member_authorization.py',
        'nicegui_app/services/member_portal.py',
        'nicegui_app/services/member_setup.py',
        'nicegui_app/services/member_security.py',
        'nicegui_app/services/identity_recovery.py',
        'nicegui_app/ui/teacher_reader_controls.py',
        'nicegui_app/ui/page_routes/teacher_rosters.py',
        'nicegui_app/ui/page_routes/member_security.py',
        'nicegui_app/ui/page_routes/members.py',
        'nicegui_app/ui/roster_workspace.py',
        'nicegui_app/ui/roster_workspace.js',
        'migrations/baseline_versions/20261023_teacher_readers.py',
        'migrations/baseline_versions/20261025_command_backup_policy.py',
        'packages/roster_core/roster_core/command_backup_policy.py',
        'nicegui_app/persistence/backup_policy.py',
        'nicegui_app/services/workflow_parts/persistence.py',
        'nicegui_app/services/workflow_parts/recovery.py',
        'nicegui_app/services/workflow_parts/sharing.py',
        'nicegui_app/services/command_outcome.py',
        'nicegui_app/ui/backup_presentation.py',
        'tests/test_command_backup_policy.py',
        'scripts/local_route_acceptance.py',
        'scripts/verify_local_feature_routes.py',
        'scripts/local_release_evidence.py',
        'scripts/local_audio_evidence.py',
        'tests/test_local_acceptance_linkage.py',
        'nicegui_app/ui/page_routes/attendance_exceptions.py',
        'nicegui_app/ui/page_routes/data_lifecycle.py',
        'nicegui_app/attendance_contract.py',
        'nicegui_app/persistence/attendance_models.py',
        'nicegui_app/persistence/attendance_proofs.py',
        'nicegui_app/services/attendance_exceptions.py',
        'nicegui_app/data_lifecycle_contract.py',
        'nicegui_app/persistence/data_lifecycle_models.py',
        'nicegui_app/persistence/data_lifecycle.py',
        'nicegui_app/services/data_lifecycle.py',
)


def validate_gate_declaration(payload: object) -> None:
    if (not isinstance(payload, dict)
            or type(payload.get("schemaVersion")) is not int
            or payload.get("schemaVersion") != RELEASE_REPORT_SCHEMA_VERSION
            or payload.get("gateManifest") != GATE_MANIFEST_BINDING
            or not isinstance(payload.get("gateManifest"), dict)
            or type(payload["gateManifest"].get("version")) is not int
            or payload.get("requiredCheckIdentities") != list(REQUIRED_CHECK_IDENTITIES)):
        raise ValueError("Release check declaration does not match the source contract.")


def validate_completed_gates(payload: object) -> None:
    validate_gate_declaration(payload)
    checks = payload.get("checks")
    if (not isinstance(checks, list) or any(not isinstance(check, dict) for check in checks)
            or [check.get("name") for check in checks] != list(REQUIRED_CHECK_IDENTITIES)):
        raise ValueError("Executed release checks do not match the source contract.")
    if any(check.get("status") != "pass" or type(check.get("durationMs")) is not int
           or check["durationMs"] < 0 for check in checks):
        raise ValueError("Not every required release check has successful timing evidence.")


def _evidence_path(value: object) -> Path:
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Evidence requires an absolute physical path.")
    path = Path(value)
    if ".." in path.parts:
        raise ValueError("Escaping evidence path.")
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # Some identities refer to paths which no longer exist.
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Reparse evidence path.")
    return path.resolve()


def _evidence_name(value: object) -> str:
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("Noncanonical evidence name.")
    return value


def _evidence_digest(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Invalid evidence hash.")
    return value


def _evidence_hash(path: Path) -> str:
    if not path.is_file():
        raise ValueError("Missing evidence file.")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence_json(path: Path, checksum: str) -> object:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("Changed evidence file.")
    value = _parse_strict_json(raw)
    if _evidence_hash(path) != checksum:
        raise ValueError("Evidence changed while reading.")
    return value


def _evidence_keys(value: object, names: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != names:
        raise ValueError("Incomplete or unknown evidence fields.")


def general_execution_allocation(source: Path, scratch_root: Path, run_id: str) -> dict[str, object]:
    """Describe the original run paths, which remain verifiable after cleanup."""
    source = _evidence_path(str(source))
    scratch = _evidence_path(str(scratch_root))
    if (not isinstance(run_id, str) or re.fullmatch(r"release-general-[0-9a-f]{32}", run_id) is None
            or source.is_relative_to(scratch) or scratch.is_relative_to(source)):
        raise ValueError("Invalid general execution allocation.")
    workspace = _evidence_path(str(scratch / run_id))
    return {"schemaVersion": 1, "runId": run_id, "cwd": str(source), "scratchRoot": str(scratch),
            "workspace": str(workspace), "pytestJUnit": str(workspace / "logs" / "full-pytest.xml")}


def full_pytest_command(python: Path, allocation: object) -> list[str]:
    """Keep full discovery and the existing JUnit options; accept no selectors."""
    _evidence_keys(allocation, {"schemaVersion", "runId", "cwd", "scratchRoot", "workspace", "pytestJUnit"})
    if (type(allocation["schemaVersion"]) is not int or allocation["schemaVersion"] != 1
            or any(type(allocation[name]) is not str for name in allocation if name != "schemaVersion")
            or allocation != general_execution_allocation(
                Path(allocation["cwd"]), Path(allocation["scratchRoot"]), allocation["runId"])):
        raise ValueError("Changed general execution allocation.")
    pytest_temp = Path(allocation["workspace"]) / "temp" / "p"
    return [str(_evidence_path(str(python))), "-X", "utf8", "-m", "pytest", "-q",
            "-p", "scripts.verification_test_tools", "--junitxml", allocation["pytestJUnit"],
            "-o", "junit_family=xunit2", "--basetemp", str(pytest_temp)]


def validate_acceptance_preparation_metadata(value: object, *, source_root: Path) -> None:
    """Bind preparation metadata only; this cannot admit full release acceptance.

    The source producer validates the complete allocation against its unchanged
    mobile contract. This consumer independently preserves its provenance and
    unexecuted status without importing a runtime producer or application code.
    """
    _evidence_keys(value, {"schemaVersion", "scope", "metadataOnly", "sourceRoot", "sourceBindings",
        "runtimeStatus", "completeReleaseAcceptance", "general", "questionnaire", "serviceRegressions", "focusedBrowserRegressions",
        "restoreReconciliation", "fullMobile", "originalSupplementary", "relatedGeneralMobile", "manual", "teacherReaderSupplement", "teacherResourceSupplement", "internalLifetimeSupplement", "featureRouteSupplement"})
    if (type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
            or value["scope"] != "acceptance-allocation-preparation" or value["metadataOnly"] is not True
            or _evidence_path(value["sourceRoot"]) != source_root
            or value["runtimeStatus"] != "NOT_RUN" or value["completeReleaseAcceptance"] != "NOT_ACCEPTED"):
        raise ValueError("Acceptance preparation metadata cannot claim runtime or release acceptance.")
    bindings = value["sourceBindings"]
    _evidence_keys(bindings, set(ACCEPTANCE_ALLOCATION_SOURCE_NAMES))
    for name, checksum in bindings.items():
        if _evidence_hash(_evidence_path(str(source_root / name))) != _evidence_digest(checksum):
            raise ValueError("Acceptance allocation source binding changed.")
    for name in ("general", "questionnaire", "restoreReconciliation", "fullMobile", "relatedGeneralMobile", "manual"):
        if not isinstance(value[name], dict) or value[name].get("status") != "NOT_RUN":
            raise ValueError("Acceptance preparation section cannot claim executed evidence.")
    if value["general"].get("gateIdentities") != list(REQUIRED_CHECK_IDENTITIES):
        raise ValueError("Acceptance preparation general gate allocation differs.")
    if value['general'].get('interfaceSound') != interface_sound_allocation(source_root):
        raise ValueError('Sound proof allocation or source bindings changed.')
    completion=value['general'].get('completion')
    expected_completion=dict(status='PREPARED_NOT_RUN',option='--complete-evidence',
        producer='scripts/verify_release_candidate.py:complete_main',
        consumer='nicegui_app/release_gates.py:validate_release_completion',
        groups=['first-use','member-timezone','member-withdrawal','mobile-acceptance','teacher-reader','teacher-cold-resource','internal-lifetime-resource'],
        mandatoryServiceCases=52,reusesGeneralControls=True,completeReleaseAcceptance=False)
    if (type(completion) is not dict or set(completion)!=set(expected_completion)
            or any(type(completion[k]) is not type(v) or completion[k]!=v for k,v in expected_completion.items())):
        raise ValueError('Release completion preparation cannot replace runtime or operational acceptance.')
    _validate_questionnaire_route_preparation(value['questionnaire'], source_root)
    from scripts.teacher_reader_acceptance import obligations as reader_obligations
    from scripts.local_route_acceptance import allocation as feature_route_allocation
    if value['featureRouteSupplement'] != feature_route_allocation():
        raise ValueError('Attendance/lifecycle supplemental route allocation differs or claims execution.')
    if value['teacherReaderSupplement'] != reader_obligations():
        raise ValueError('Teacher reader supplementary browser allocation differs or claims execution.')
    from scripts.teacher_resource_evidence import allocation as teacher_resource_allocation, canonical as resource_canonical
    if resource_canonical(value['teacherResourceSupplement']) != resource_canonical(teacher_resource_allocation()):
        raise ValueError('Teacher resource supplementary allocation differs or claims complete acceptance.')
    from scripts.internal_lifetime_contract import allocation as internal_lifetime_allocation
    if resource_canonical(value['internalLifetimeSupplement']) != resource_canonical(internal_lifetime_allocation()):
        raise ValueError('Internal lifetime supplementary allocation differs or claims complete acceptance.')
    if value['questionnaire'].get('profileSettingsSubproofs') != {'F10':['head-classification-edit']}:
        raise ValueError('Missing classification functional proof allocation.')
    if value['questionnaire'].get('soundSubproofs')!={key:[list(row) for row in rows] for key,rows in INTERFACE_SOUND_FORM_STEPS.items()}:
        raise ValueError('Missing questionnaire sound subproof allocation.')
    form=ast.parse((source_root/'scripts/verify_availability_collection.py').read_text(encoding='utf-8'))
    formal_nodes=[n for n in form.body if isinstance(n,ast.FunctionDef) and n.name=='complete']
    core_nodes=[n for n in form.body if isinstance(n,ast.FunctionDef) and n.name=='_complete']
    if len(formal_nodes)!=1 or len(core_nodes)!=1:
        raise ValueError('Questionnaire formal/core retained consumer binding changed.')
    formal,form_core=formal_nodes[0],core_nodes[0]
    body=formal.body
    if body and isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and isinstance(body[0].value.value,str):
        body=body[1:]
    formal_expected=ast.parse('def complete(report):\n    return _complete(report)').body[0]
    core_expected=ast.parse('def _complete(report, selected=None):\n    pass').body[0]
    statuses_expected=ast.parse("statuses = ('PASS',) if selected is None else ('PASS','HUMAN_REQUIRED_PENDING')").body[0]
    if (ast.dump(formal.args)!=ast.dump(formal_expected.args) or len(body)!=1
            or ast.dump(body[0])!=ast.dump(formal_expected.body[0])
            or formal.decorator_list or formal.returns is not None or formal.type_comment is not None
            or getattr(formal,'type_params',[]) or ast.dump(form_core.args)!=ast.dump(core_expected.args)
            or form_core.decorator_list or form_core.returns is not None or form_core.type_comment is not None
            or getattr(form_core,'type_params',[])
            or not any(ast.dump(n)==ast.dump(statuses_expected) for n in form_core.body)):
        raise ValueError('Questionnaire formal/core retained consumer binding changed.')
    sound_guard=ast.parse("try:\n    validate_interface_sound_form_cohort(report,ROOT,_local_profile=selected)\nexcept (ValueError,TypeError,KeyError):\n    return False").body[0]
    if not any(isinstance(n,ast.Try) and ast.dump(n)==ast.dump(sound_guard) for n in form_core.body):
        raise ValueError('Questionnaire sound retained consumer guard changed.')
    mobile_tree=ast.parse((source_root/'scripts/mobile_evidence_collector.py').read_text(encoding='utf-8'))
    member_consumer=next(n for n in mobile_tree.body if isinstance(n,ast.FunctionDef) and n.name=='member_entry_errors')
    calls=[n for n in ast.walk(member_consumer) if isinstance(n,ast.Call) and ast.unparse(n.func)=='validate_interface_sound_journey']
    if (len(calls)!=1 or len(calls[0].keywords)!=4
            or {k.arg for k in calls[0].keywords}!={'engine','profile','actor','_local_profile'}
            or not any(k.arg=='_local_profile' and isinstance(k.value,ast.Name)
                and k.value.id=='_local_profile' for k in calls[0].keywords)):
        raise ValueError('Member Help sound retained consumer guard changed.')
    expected=ast.parse("if row['case'] == 'F10':\n    if not isinstance(proof,dict) or not valid_questionnaire_settings(proof) or not valid_head_backup_policies(proof):\n        return False\nelif row['case'] == 'F09' and (not isinstance(proof,dict) or not valid_head_backup_policies(proof,case='F09')):\n    return False\nelif isinstance(proof,dict) and any(k in proof for k in ('classificationSettingsProof','classificationSettingsContext')):\n    return False").body[0]
    if not any(isinstance(n,ast.If) and ast.dump(n)==ast.dump(expected) for n in ast.walk(form_core)):
        raise ValueError('Classification retained consumer guard changed.')
    mobile = value["fullMobile"]
    if (mobile.get("releaseProducerStatus") != "PREPARED_NOT_RUN"
            or mobile.get("coreProducerStatus") != "PREPARED_NOT_RUN"
            or mobile.get("coverageProducerStatus") != "PREPARED_NOT_RUN"
            or mobile.get("releaseOutput") != "mobile-acceptance/artifacts/mobile-report.json"
            or value["relatedGeneralMobile"].get("providesFullMobileFragment") is not False):
        raise ValueError("Unallocated mobile coverage cannot be promoted by preparation metadata.")
    mobile_coordinator = mobile.get('mobileCoordinator')
    expected_mobile = dict(status='PREPARED_NOT_RUN', group='mobile-acceptance', output='mobile-acceptance',
        requiresCleanSource=True, functionalSlices=17, coverageCells=1430, coreWindows=150,
        performanceTargets=20, lifecycleCases=8, separateMemberPerformanceSamples=5,
        measurementPhases=['core-interactions','supplementary-performance','performance-remainder',
            'supplementary-lifecycle','supplementary-member-performance'],
        launcherDeadlineSeconds=86400, completeReleaseAcceptance=False)
    if (type(mobile_coordinator) is not dict or set(mobile_coordinator) != set(expected_mobile)
            or any(type(mobile_coordinator[k]) is not type(v) or mobile_coordinator[k] != v for k,v in expected_mobile.items())):
        raise ValueError('Coherent mobile preparation cannot replace runtime or complete release evidence.')
    _validate_coverage_preparation(mobile, source_root)
    remainder = mobile.get('performanceRemainder')
    expected_remainder = dict(status='PREPARED_NOT_RUN',group='mobile-performance-remainder',option='--performance-remainder',output='performance-remainder',owner='nicegui-chromium',targets=['page:/access-control', 'page:/audit', 'page:/devotional', 'page:/engineering', 'page:/getting-started', 'page:/guide', 'page:/handover', 'page:/platform', 'page:/rosters/history', 'page:/settings', 'page:/support', 'page:/system-architecture', 'state:/rosters/{roster_week_id}/adjustments:replacement', 'state:/rosters/{roster_week_id}:draft-saved', 'state:/rosters/{roster_week_id}:published'],samplesPerTarget=5,fixtures=15,observations=75,runtimeStatus='NOT_RUN',completeReleaseAcceptance=False,standaloneAssemblable=False,deadlineSeconds=36000)
    if (type(remainder) is not dict or set(remainder)!=set(expected_remainder)
            or any(type(remainder[key]) is not type(value) or remainder[key]!=value for key,value in expected_remainder.items())
            or mobile.get('performanceWithoutPreparedAdapter')!=[]):
        raise ValueError('Remaining performance allocation is incomplete or claims acceptance.')
    core = mobile.get('coreAdapter')
    if (type(core) is not dict or type(core.get('observations')) is not int
            or type(core.get('completeReleaseAcceptance')) is not bool or type(core.get('standaloneAssemblable')) is not bool
            or core != dict(status='PREPARED_NOT_RUN', group='mobile-core-interactions', option='--core-interactions',
                output='core-interactions', owner='nicegui-chromium', observations=150, fixtures=['roster','directory','drawer'],
                runtimeStatus='NOT_RUN', completeReleaseAcceptance=False, standaloneAssemblable=False)):
        raise ValueError('Core preparation does not prove execution or complete acceptance.')
    coordinator = mobile.get('functionalCoordinator')
    if (type(coordinator) is not dict or type(coordinator.get('requiresCleanSource')) is not bool
            or type(coordinator.get('completeReleaseAcceptance')) is not bool
            or type(coordinator.get('cells')) is not int or type(coordinator.get('deadlineSeconds')) is not int
            or coordinator != dict(status='PREPARED_NOT_RUN',
            group='mobile-functional-coverage', option='--functional-coverage', output='functional-coverage',
            cells=1430, owners=['nicegui-chromium', 'workbench-webkit', 'public-viewer'],
            slices=['public-viewer', 'workbench-pages', 'workbench-states', 'member-entry', 'member-daily',
                'head-availability', 'member-exchange', 'member-restoration', 'member-reciprocal',
                'head-administration', 'system-identity', 'system-transfer', 'system-delivery',
                'system-coordination', 'system-obligation', 'system-deadline', 'system-occupancy'],
            requiresCleanSource=True, completeReleaseAcceptance=False, runtimeStatus='NOT_RUN',
            deadlineSeconds=40800)):
        raise ValueError('Functional coordinator preparation allocation differs.')
    regressions = value["serviceRegressions"]
    if (not isinstance(regressions, list) or len(regressions) != 6
            or any(not isinstance(row, dict) or row.get("status") != "NOT_RUN" for row in regressions)
            or [row.get("identity") for row in regressions] != ["first-use", "member-timezone", "member-withdrawal", "member-profile-settings", "publication-notices", "teacher-readers"]
            or not isinstance(value["originalSupplementary"], dict)):
        raise ValueError("Invalid unexecuted supplemental allocation metadata.")
    integration=value['originalSupplementary'].get('integration')
    expected_integration=dict(status='PREPARED_NOT_RUN',schemaVersion=2,runtimeStatus='NOT_RUN',
        callableOwners={'lifecycle':['nicegui-chromium'],'performance':['nicegui-chromium','public-viewer'],'member-performance':[]},
        memberOutsideMobileContract=True,standaloneAssemblable=False,completeReleaseAcceptance=False)
    if (type(integration) is not dict or set(integration)!=set(expected_integration)
            or any(type(integration[k]) is not type(v) or integration[k]!=v for k,v in expected_integration.items())):
        raise ValueError('Supplementary integration does not establish complete acceptance.')
    withdrawal=regressions[2]
    if (withdrawal.get('nodeIds')!=withdrawal_service_node_ids(source_root) or withdrawal.get('owner')!='automated_test_suite'
            or withdrawal.get('launcherGroup') is not None or withdrawal.get('output')!='raw/gates/automated_test_suite/full-pytest.xml'):
        raise ValueError('Withdrawal service allocation differs from its producer.')
    if regressions[3] != dict(identity='member-profile-settings',nodeIds=profile_service_node_ids(source_root),
            launcherGroup=None,owner='automated_test_suite',output='raw/gates/automated_test_suite/full-pytest.xml',status='NOT_RUN'):
        raise ValueError('Profile setting service allocation mismatch.')
    if regressions[4] != dict(identity='publication-notices',nodeIds=publication_notice_service_node_ids(source_root),
            launcherGroup=None,owner='automated_test_suite',output='raw/gates/automated_test_suite/full-pytest.xml',status='NOT_RUN'):
        raise ValueError('Publication notice service allocation mismatch.')
    if regressions[5] != dict(identity='teacher-readers',nodeIds=teacher_reader_service_node_ids(source_root),
            launcherGroup=None,owner='automated_test_suite',output='raw/gates/automated_test_suite/full-pytest.xml',status='NOT_RUN'):
        raise ValueError('Teacher reader service allocation mismatch.')
    if value['focusedBrowserRegressions'] != [dict(identity='member-withdrawal',launcherGroup='member-withdrawal',
            status='PREPARED_NOT_RUN',cases=[f'{engine}:{branch}' for engine in ('chromium','webkit') for branch in ('unmanaged','managed')],
            route='/members/availability',viewport='390x844',locale='zh-HK',theme='light',renderer='A',providesMobileFragment=False)]:
        raise ValueError('Focused withdrawal allocation mismatch.')


def required_service_node_ids(source):
    """Preserve the original cases and require the exact new service identities."""
    launcher=ast.parse((source/'scripts/verify_questionnaire_release.py').read_text(encoding='utf-8'))
    result=[]
    for constant,count in (('FIRST_USE_NODE_IDS',5),('MEMBER_TIMEZONE_NODE_IDS',4)):
        values=[n.value for n in launcher.body if isinstance(n,ast.Assign) and len(n.targets)==1
                and isinstance(n.targets[0],ast.Name) and n.targets[0].id==constant]
        if len(values)!=1:raise ValueError('Missing or duplicate service allocation.')
        allocated=ast.literal_eval(values[0])
        if type(allocated) is not tuple or len(allocated)!=count or any(type(x) is not str for x in allocated):
            raise ValueError('Malformed service allocation.')
        actual=[];seen=set()
        for node_id in allocated:
            path,name=node_id.split('::');name=name.split('[')[0]
            if (path,name) in seen:continue
            seen.add((path,name))
            if path not in ('tests/test_questionnaire_application_runtime.py','tests/test_member_exchanges.py'):
                raise ValueError('Unexpected service producer.')
            functions=[n for n in ast.parse((source/path).read_text(encoding='utf-8')).body
                       if isinstance(n,ast.FunctionDef) and n.name==name]
            if len(functions)!=1:raise ValueError('Missing or duplicate service test.')
            if name in ('test_closed_collection_then_empty_creation_uses_real_first_use_flow',
                        'test_closed_collection_then_empty_future_enrolment_preserves_other_year'):
                declaration="pytest.mark.parametrize('role', ['study_prefect', 'assistant_head'])"
                labels=('study_prefect','assistant_head')
            elif name=='test_member_readiness_and_home_agree_at_hong_kong_midnight':
                declaration=("pytest.mark.parametrize(('utc_clock', 'expected_reference'), "
                    "[(datetime(2026, 9, 7, 15, 59, 59), '2026-09-07T23:59:59+08:00'), "
                    "(datetime(2026, 9, 7, 16, 0, 0), '2026-09-08T00:00:00+08:00')], "
                    "ids=('before-hk-midnight', 'at-hk-midnight'))")
                labels=('before-hk-midnight','at-hk-midnight')
            elif name in ('test_managed_nonempty_creation_and_existing_baseline_edits_remain_rejected',
                          'test_member_duties_reorder_at_hong_kong_midnight_without_changing_occupancy',
                          'test_member_reads_preserve_missing_timezone_behavior'):
                declaration=None;labels=('',)
            else:raise ValueError('Unsupported service identity.')
            expected=[] if declaration is None else [ast.dump(ast.parse(declaration,mode='eval').body)]
            if [ast.dump(d) for d in functions[0].decorator_list]!=expected:
                raise ValueError('Service parameter identity drift.')
            actual.extend(path+'::'+name+('['+label+']' if label else '') for label in labels)
        if list(allocated)!=actual:raise ValueError('Allocated service identities differ from source.')
        result.extend(actual)
    result.extend(withdrawal_service_node_ids(source))
    path='tests/test_questionnaire_application_runtime.py'
    name='test_verified_isolated_restore_reconciles_exact_response_application_and_receipt'
    declarations=[n for n in ast.parse((source/path).read_text(encoding='utf-8')).body
                  if isinstance(n,ast.FunctionDef) and n.name==name]
    if len(declarations)!=1 or declarations[0].decorator_list:raise ValueError('Restore identity drift.')
    result.append(path+'::'+name)
    if len(result)!=14 or len(set(result))!=14:raise ValueError('Mandatory service allocation drift.')
    result.extend(profile_service_node_ids(source))
    result.extend(publication_notice_service_node_ids(source))
    result.extend(teacher_reader_service_node_ids(source))
    return result


def teacher_reader_service_node_ids(source):
    """Exact ten mandatory real-service identities, consumed by full-pytest JUnit."""
    path = 'tests/test_teacher_readers.py'
    allocation = ast.parse((source / 'scripts/teacher_reader_acceptance.py').read_text(encoding='utf-8'))
    declarations = [node.value for node in allocation.body if isinstance(node, ast.Assign)
        and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'SERVICE_NAMES']
    if len(declarations) != 1:
        raise ValueError('Teacher service allocation is missing or duplicated.')
    names = ast.literal_eval(declarations[0])
    functions = [node for node in ast.parse((source / path).read_text(encoding='utf-8')).body
                 if isinstance(node, ast.FunctionDef) and node.name.startswith('test_')]
    if (type(names) is not tuple or len(names) != 10 or len(set(names)) != 10
            or [node.name for node in functions] != list(names) or any(node.decorator_list for node in functions)):
        raise ValueError('Teacher service declarations do not match their mandatory allocation.')
    return [path + '::' + name for name in names]


def publication_notice_service_node_ids(source):
    """Bind all eighteen publication-notice cases without importing the application."""
    path='tests/test_publication_notifications.py'
    tree=ast.parse((source/path).read_text(encoding='utf-8'))
    declarations={
        'test_initial_publication_freezes_effective_team_and_safe_private_destination':None,
        'test_material_correction_notifies_removed_assignee_and_freezes_historical_version':None,
        'test_nonweekly_publications_notify_only_actual_assignees':("pytest.mark.parametrize('mode',['cp','custom-weekly','custom-cp'])",('cp','custom-weekly','custom-cp')),
        'test_withdrawal_replay_and_explicit_republication_record_exact_events':None,
        'test_publication_notice_and_intent_rollback_with_original_command':("pytest.mark.parametrize('phase',['store','command','intent'],ids=['after-store','after-command','after-intent-insert'])",('after-store','after-command','after-intent-insert')),
        'test_committed_backup_pending_and_original_replay_do_not_duplicate_notice':None,
        'test_nonempty_backup_restore_reconciles_event_audience_and_exact_read_state':None,
        'test_readiness_rejects_missing_or_tampered_publication_notice_history':("pytest.mark.parametrize('tamper',['notice','event','whole-history','frozen-json'])",('notice','event','whole-history','frozen-json')),
        'test_later_membership_selection_keeps_frozen_audience_and_actual_date_authority':None,
        'test_private_inbox_keys_do_not_grant_another_person_or_revoked_login_read_access':None,
        'test_applied_exchange_child_gets_one_publication_event_without_repeating_parent_consent':None,
    }
    functions=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith('test_')]
    if len(functions)!=len(declarations) or {n.name for n in functions}!=set(declarations):
        raise ValueError('Publication notice service declaration drift.')
    result=[]
    for name,specification in declarations.items():
        function=next(n for n in functions if n.name==name)
        expected=[] if specification is None else [ast.dump(ast.parse(specification[0],mode='eval').body)]
        if not isinstance(function,ast.FunctionDef) or [ast.dump(n) for n in function.decorator_list]!=expected:
            raise ValueError('Publication notice service parameters changed.')
        result.extend(path+'::'+name+('['+label+']' if label else '')
            for label in (('',) if specification is None else specification[1]))
    if len(result)!=18 or len(set(result))!=18:
        raise ValueError('Publication notice service identities are incomplete.')
    return result


def profile_service_node_ids(source):
    tree=ast.parse((source/'scripts/member_profile_settings_contract.py').read_text(encoding='utf-8'))
    declarations=[n.value for n in tree.body if isinstance(n,ast.Assign) and len(n.targets)==1
        and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='PROFILE_SERVICE_NODE_IDS']
    if len(declarations)!=1:raise ValueError('Missing profile service allocation.')
    result=ast.literal_eval(declarations[0])
    if type(result) is not tuple or len(result)!=10 or len(set(result))!=10:raise ValueError('Profile service allocation changed.')
    for identity in result:
        path,name=identity.split('::')
        if path not in ('tests/test_annual_data_contacts.py','tests/test_member_year_classification.py'):
            raise ValueError('Unexpected profile service producer.')
        functions=[n for n in ast.parse((source/path).read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name==name]
        if len(functions)!=1 or functions[0].decorator_list:raise ValueError('Profile service identity changed.')
    return list(result)


def withdrawal_service_node_ids(source):
    """Bind the four existing pytest parameters without importing pytest or services."""
    path='tests/test_member_dated_availability.py'
    name='test_daily_withdrawal_branches_preserve_publication_and_original_receipt'
    tree=ast.parse((source/path).read_text(encoding='utf-8'))
    functions=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name==name]
    if len(functions)!=1 or len(functions[0].decorator_list)!=2: raise ValueError('Unsupported withdrawal test declaration.')
    expected=(('managed',[False,True],['unmanaged','questionnaire-managed']),
              ('backup_failure',[False,True],['verified','pending-then-repaired']))
    for decorator,(argument,values,ids) in zip(functions[0].decorator_list,expected):
        if (not isinstance(decorator,ast.Call) or ast.unparse(decorator.func)!='pytest.mark.parametrize'
                or len(decorator.args)!=2 or len(decorator.keywords)!=1 or decorator.keywords[0].arg!='ids'
                or ast.literal_eval(decorator.args[0])!=argument or ast.dump(decorator.args[1])!=ast.dump(ast.parse(repr(values),mode='eval').body)
                or ast.literal_eval(decorator.keywords[0].value)!=ids): raise ValueError('Withdrawal parameter identity drift.')
    return [path+'::'+name+'['+backup+'-'+branch+']' for backup in expected[1][2] for branch in expected[0][2]]


def _validate_questionnaire_route_preparation(questionnaire: dict, source_root: Path) -> None:
    """Retain the separate form route allocation without importing its producer."""
    def literal(path, name):
        tree = ast.parse((source_root / path).read_text(encoding='utf-8-sig'))
        values = [node.value for node in tree.body if isinstance(node, ast.Assign)
            and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name]
        if len(values) != 1:
            raise ValueError('Missing or duplicate questionnaire route declaration.')
        try:
            return ast.literal_eval(values[0])
        except (ValueError, TypeError, SyntaxError) as error:
            raise ValueError('Unsupported questionnaire route declaration.') from error
    obligations = literal('scripts/mobile_verification_contract.py', 'QUESTIONNAIRE_ROUTE_OBLIGATIONS')
    subcases = literal('scripts/verify_availability_collection.py', 'QUESTIONNAIRE_ROUTE_SUBCASES')
    if (not isinstance(obligations, dict) or len(obligations) != 4
            or not isinstance(subcases, dict) or set(subcases) != {'F01', 'F10'}):
        raise ValueError('Questionnaire route allocation differs.')
    if any(type(values) is not tuple or len(values) != 2 or any(type(row) is not tuple
            or len(row) != 3 or any(not isinstance(item, str) or not item for item in row)
            for row in values) for values in subcases.values()):
        raise ValueError('Malformed questionnaire route subcases.')
    rows = []
    derived = {'F01': [], 'F10': []}
    for route, detail in obligations.items():
        if (not isinstance(route, str) or not route.startswith('/members/')
                or type(detail) is not tuple or len(detail) != 4
                or any(not isinstance(item, str) or not item for item in detail)):
            raise ValueError('Malformed questionnaire route obligation.')
        handler, actor, case, observation = detail
        if case not in derived or actor != {'F01': 'member', 'F10': 'head'}[case]:
            raise ValueError('Questionnaire route actor or owner differs.')
        derived[case].append([observation, actor, route])
        rows.append(dict(route=route, handler=handler, actor=actor, case=case,
            observation=observation, gate='availability_questionnaire_matrix', group='form'))
    expected = {case: [list(row) for row in values] for case, values in subcases.items()}
    if (any(len(rows) != 2 for rows in derived.values()) or expected != derived
            or questionnaire.get('routeSubcases') != expected
            or questionnaire.get('routeObligations') != rows):
        raise ValueError('Missing, additional or changed questionnaire route preparation.')


def _validate_coverage_preparation(mobile: dict, source_root: Path) -> None:
    """Check the prepared/unallocated partition; no runtime result is admitted.

    The source-owned collector derives profiles and assertions from the unchanged
    mobile contract. The retained reader checks its exact partition and statuses,
    independently of the diagnostic fragment and without importing application code.
    """
    adapters = mobile.get("coverageAdapters")
    if not isinstance(adapters, list) or len(adapters) != 17:
        raise ValueError("Missing or additional prepared coverage adapter.")
    for adapter, identity, group, remaining_count in zip(adapters,
            ("public-viewer", "workbench-pages", "workbench-states", "member-entry", "member-daily", "head-availability", "member-exchange", "member-restoration", "member-reciprocal", "head-administration", "system-identity", "system-transfer", "system-delivery", "system-coordination", "system-obligation", "system-deadline", "system-occupancy"),
            ("mobile-public-coverage", "mobile-workbench-coverage", "mobile-workbench-state-coverage", "mobile-member-entry-coverage", "mobile-member-daily-coverage", "mobile-head-availability-coverage", "mobile-member-exchange-coverage", "mobile-member-restoration-coverage", "mobile-member-reciprocal-coverage", "mobile-head-administration-coverage", "mobile-system-identity-coverage", "mobile-system-transfer-coverage", "mobile-system-delivery-coverage", "mobile-system-coordination-coverage", "mobile-system-obligation-coverage", "mobile-system-deadline-coverage", "mobile-system-occupancy-coverage"), (1372, 1034, 1302, 1346, 1346, 1364, 1326, 1420, 1266, 1290, 1402, 1402, 1402, 1402, 1402, 1402, 1402)):
        _evidence_keys(adapter, {"schemaVersion", "identity", "launcherGroup", "adapterStatus",
            "cases", "screenshots", "remainingCoverage"})
        if (type(adapter["schemaVersion"]) is not int or adapter["schemaVersion"] != 1
                or adapter["identity"] != identity or adapter["launcherGroup"] != group
                or adapter["adapterStatus"] != "PREPARED_NOT_RUN"
                or type(adapter["remainingCoverage"]) is not int
                or adapter["remainingCoverage"] != remaining_count):
            raise ValueError("Prepared adapter cannot claim executed coverage or a different allocation.")
    adapter, workbench, states, member, daily, head, exchange, restoration, reciprocal, administration, system_identity, system_transfer, system_delivery, system_coordination, system_obligation, system_deadline, system_occupancy = adapters

    def identities(rows, fields, count):
        if not isinstance(rows, list) or len(rows) != count:
            raise ValueError("Missing or additional coverage identities.")
        result = set()
        for row in rows:
            _evidence_keys(row, fields)
            if any(not isinstance(value, str) or not value for value in row.values()):
                raise ValueError("Malformed coverage identity.")
            key = (row["scenarioId"], row["profileId"])
            if key in result:
                raise ValueError("Duplicate coverage identity.")
            result.add(key)
        return result

    fields = {"scenarioId", "profileId"}
    complete = identities(mobile.get("coverage"), fields, 1430)
    prepared = identities(adapter["cases"], fields | {"readyAssertion", "resultAssertion"}, 58)
    workbench_prepared = identities(workbench["cases"],
        fields | {"readyAssertion", "resultAssertion", "owner"}, 396)
    states_prepared = identities(states["cases"], fields | {"readyAssertion", "resultAssertion", "owner"}, 128)
    member_prepared = identities(member['cases'], fields | {'readyAssertion', 'resultAssertion', 'owner'}, 84)
    daily_prepared = identities(daily['cases'], fields | {'readyAssertion', 'resultAssertion', 'owner'}, 84)
    head_prepared = identities(head['cases'], fields | {'readyAssertion', 'resultAssertion', 'owner'}, 66)
    exchange_prepared = identities(exchange['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 104)
    restoration_prepared = identities(restoration['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 10)
    reciprocal_prepared = identities(reciprocal['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 164)
    administration_prepared = identities(administration['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 140)
    system_identity_prepared = identities(system_identity['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_transfer_prepared = identities(system_transfer['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_delivery_prepared = identities(system_delivery['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_coordination_prepared = identities(system_coordination['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_obligation_prepared = identities(system_obligation['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_deadline_prepared = identities(system_deadline['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    system_occupancy_prepared = identities(system_occupancy['cases'], fields | {'readyAssertion','resultAssertion','owner'}, 28)
    remaining = identities(mobile.get("unallocatedCoverage"), fields, 0)
    partitions = (prepared, workbench_prepared, states_prepared, member_prepared, daily_prepared, head_prepared, exchange_prepared, restoration_prepared, reciprocal_prepared, administration_prepared, system_identity_prepared, system_transfer_prepared, system_delivery_prepared, system_coordination_prepared, system_obligation_prepared, system_deadline_prepared, system_occupancy_prepared, remaining)
    if (any(left & right for index, left in enumerate(partitions) for right in partitions[index+1:])
            or set().union(*partitions) != complete):
        raise ValueError("Prepared coverage does not partition the source contract.")
    expected_counts = {"public:entrance": 26, "viewer:valid": 26,
        "viewer:revoked": 2, "viewer:wrong-key": 2, "viewer:expired": 2}
    if (set(key[0] for key in prepared) != set(expected_counts)
            or any(sum(key[0] == name for key in prepared) != count for name, count in expected_counts.items())
            or any(name.startswith(("public:", "viewer:")) for name, _ in remaining)):
        raise ValueError("Prepared adapter has wrong fragment ownership.")
    tree = ast.parse((source_root / 'scripts/mobile_verification_contract.py').read_text(encoding='utf-8-sig'))

    def literal(nodes, name):
        values = [node.value for node in nodes if isinstance(node, ast.Assign)
            and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name]
        if len(values) != 1:
            raise ValueError('Missing or duplicate mobile profile declaration.')
        return values[0]

    try:
        sizes = ast.literal_eval(literal(tree.body, 'VIEWPORTS'))
        engines = ast.literal_eval(literal(tree.body, 'ENGINES'))
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'required_profiles']
        if len(functions) != 1:
            raise ValueError('Missing mobile profile declaration.')
        variants_expression = literal(functions[0].body, 'variants')
        if not isinstance(variants_expression, ast.IfExp):
            raise ValueError('Unsupported mobile variants declaration.')
        variants = ast.literal_eval(variants_expression.body)
        if (engines != ('chromium', 'webkit') or type(sizes) is not tuple or len(sizes) != 8
                or any(type(size) is not tuple or len(size) != 2
                    or any(type(number) is not int or number < 1 for number in size) for size in sizes)
                or variants != ('dark', 'english', 'text200', 'reduced', 'forced')):
            raise ValueError('Unsupported mobile profiles.')
    except (TypeError, SyntaxError) as error:
        raise ValueError('Malformed mobile profile declaration.') from error
    full_profiles = {f'{engine}:{width}x{height}:default' for engine in engines for width, height in sizes}
    full_profiles |= {f'{engine}:390x844:{variant}' for engine in engines for variant in variants}
    default_profiles = {f'{engine}:390x844:default' for engine in engines}
    if any({profile for name, profile in prepared if name == scenario} !=
            (full_profiles if scenario in ('public:entrance', 'viewer:valid') else default_profiles)
            for scenario in expected_counts):
        raise ValueError('Prepared adapter profile identities differ from the contract.')
    for row in adapter["cases"]:
        state = row["scenarioId"].split(":", 1)[1]
        ready, result = (("identity-options-visible", "identity-navigation") if state == "entrance"
            else ("fixture:" + state, "decryption:" + state))
        if (row["readyAssertion"], row["resultAssertion"]) != (ready, result):
            raise ValueError("Prepared adapter assertions changed.")
    captures = adapter["screenshots"]
    expected_captures = [f"artifacts/{name}-{engine}.png" for name in
        ("public-entrance", "viewer-valid", "viewer-revoked", "viewer-wrong-key", "viewer-expired")
        for engine in ("chromium", "webkit")]
    if captures != expected_captures:
        raise ValueError("Prepared adapter capture allocation changed.")
    _validate_workbench_preparation(workbench, workbench_prepared, remaining,
                                   full_profiles, default_profiles, tree, source_root)
    _validate_workbench_state_preparation(states, states_prepared, remaining, tree)
    member_routes = ('/members', '/members/help', '/members/security')
    declarations = [n.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name) and n.targets[0].id == 'MEMBER_ROUTES']
    if len(declarations) != 1:
        raise ValueError('Missing Member source declaration.')
    source_members = ast.literal_eval(declarations[0])
    if (not isinstance(declarations[0], ast.Dict) or type(source_members) is not dict
            or len(source_members) != len(declarations[0].keys)
            or any(source_members.get(route) != 'member' for route in member_routes)):
        raise ValueError('Member entry route or authority changed.')
    member_profiles = full_profiles | {f'{engine}:390x844:keyboard-proxy' for engine in engines}
    if member_prepared != {(f'member:{route}', profile) for route in member_routes for profile in member_profiles}:
        raise ValueError('Member entry profile allocation changed.')
    for row in member['cases']:
        if (row['readyAssertion'] != 'authorized:member:main-visible-and-connected'
                or row['resultAssertion'] != 'fixture-records-visible-layout-touch-focus'
                or row['owner'] != ('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Member entry assertions or ownership changed.')
    if member['screenshots'] != [f'artifacts/member-entry-{route.rsplit("/",1)[-1]}-{engine}.png'
            for route in member_routes for engine in engines]:
        raise ValueError('Member entry screenshot allocation changed.')

    daily_routes = ('/members/availability', '/members/notifications', '/members/reading')
    declarations = [n.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name) and n.targets[0].id == 'MEMBER_ROUTES']
    if len(declarations) != 1:
        raise ValueError('Missing Member source declaration.')
    source_members = ast.literal_eval(declarations[0])
    if (not isinstance(declarations[0], ast.Dict) or type(source_members) is not dict
            or len(source_members) != len(declarations[0].keys)
            or any(source_members.get(route) != 'member' for route in daily_routes)):
        raise ValueError('Member daily route or authority changed.')
    member_profiles = full_profiles | {f'{engine}:390x844:keyboard-proxy' for engine in engines}
    if daily_prepared != {(f'member:{route}', profile) for route in daily_routes for profile in member_profiles}:
        raise ValueError('Member daily profile allocation changed.')
    for row in daily['cases']:
        if (row['readyAssertion'] != 'authorized:member:main-visible-and-connected'
                or row['resultAssertion'] != 'fixture-records-visible-layout-touch-focus'
                or row['owner'] != ('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Member daily assertions or ownership changed.')
    if daily['screenshots'] != [f'artifacts/member-daily-{route.rsplit("/",1)[-1]}-{engine}.png'
            for route in daily_routes for engine in engines]:
        raise ValueError('Member daily screenshot allocation changed.')

    head_routes = ('/members/head/availability', '/members/head/availability/manage',
                   '/members/head/availability/manage/{person_id}')
    if any(source_members.get(route) != 'team-head' for route in head_routes):
        raise ValueError('Head availability source authority changed.')
    detail_profiles = {f'{engine}:{size}:{variant}' for engine in engines for size, variant in
        (('390x844','default'), ('320x760','default'), ('844x390','default'),
         ('390x844','text200'), ('390x844','keyboard-proxy'))}
    if head_prepared != {(f'member:{route}', profile) for route in head_routes
            for profile in (detail_profiles if '{' in route else member_profiles)}:
        raise ValueError('Head availability profile allocation changed.')
    for row in head['cases']:
        if (row['readyAssertion'] != 'authorized:team-head:main-visible-and-connected'
                or row['resultAssertion'] != 'fixture-records-visible-layout-touch-focus'
                or row['owner'] != ('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Head availability assertion or owner changed.')
    if head['screenshots'] != [f'artifacts/head-availability-{branch}-{engine}.png'
            for branch in ('review-queue','people-directory','managed-guidance','unmanaged-maintenance') for engine in engines]:
        raise ValueError('Head availability checkpoint allocation changed.')

    exchange_routes = ('/members/exchanges/new','/members/exchanges','/members/exchanges/{request_id}',
        '/members/head/exchanges','/members/head/exchanges/{request_id}')
    if any(source_members.get(route)!=('team-head' if '/head/' in route else 'member') for route in exchange_routes):
        raise ValueError('Exchange source authority changed.')
    if exchange_prepared != {(f'member:{route}', profile) for route in exchange_routes
            for profile in (detail_profiles if '{' in route else member_profiles)}:
        raise ValueError('Exchange profile allocation changed.')
    for row in exchange['cases']:
        authority='team-head' if '/head/' in row['scenarioId'] else 'member'
        if (row['readyAssertion']!=f'authorized:{authority}:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Exchange assertion or owner changed.')
    if exchange['screenshots'] != [f'artifacts/member-exchange-{name}-{engine}.png'
            for name in ('new','own-index','own-detail','head-index','head-detail') for engine in engines]:
        raise ValueError('Exchange checkpoint allocation changed.')


    route='/members/exchanges/{identity}/reversal'
    if source_members.get(route)!='member' or restoration_prepared!={(f'member:{route}',p) for p in detail_profiles}:
        raise ValueError('Restoration source authority or profiles changed.')
    for row in restoration['cases']:
        if (row['readyAssertion']!='authorized:member:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Restoration assertion or owner changed.')
    if restoration['screenshots']!=[f'artifacts/member-restoration-review-{engine}.png' for engine in engines]:
        raise ValueError('Restoration checkpoint allocation changed.')

    reciprocal_routes = ('/members/reciprocal/new','/members/reciprocal','/members/reciprocal/{identity}',
        '/members/reciprocal/{identity}/return','/members/reciprocal/{identity}/confirm-return',
        '/members/reciprocal/{identity}/planning','/members/reciprocal/{identity}/reversal','/members/reciprocal/{identity}/waiver',
        '/members/head/reciprocal','/members/head/reciprocal/{identity}','/members/head/reciprocal/{identity}/planning')
    if any(source_members.get(route)!=('team-head' if '/head/' in route else 'member') for route in reciprocal_routes):
        raise ValueError('Reciprocal source authority changed.')
    if reciprocal_prepared!={(f'member:{route}',profile) for route in reciprocal_routes for profile in (detail_profiles if '{' in route else member_profiles)}:
        raise ValueError('Reciprocal profile allocation changed.')
    for row in reciprocal['cases']:
        authority='team-head' if '/head/' in row['scenarioId'] else 'member'
        if (row['readyAssertion']!=f'authorized:{authority}:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Reciprocal assertion or owner changed.')
    if reciprocal['screenshots']!=[f'artifacts/member-reciprocal-{branch}-{engine}.png' for branch in
            ('cover','obligation-index','obligation-detail','return','reconfirm','member-planning','restoration','waiver','head-index','head-detail','head-planning') for engine in engines]:
        raise ValueError('Reciprocal checkpoint allocation changed.')
    administration_routes = ('/members/setup','/members/head','/members/head/policy-migration','/members/head/memberships','/members/head/departures')
    if any(source_members.get(route)!=('operator' if route=='/members/setup' else 'team-head') for route in administration_routes):
        raise ValueError('Head administration source authority changed.')
    if administration_prepared!={(f'member:{route}',profile) for route in administration_routes for profile in member_profiles}:
        raise ValueError('Head administration profiles changed.')
    for row in administration['cases']:
        authority='operator' if row['scenarioId']=='member:/members/setup' else 'team-head'
        if (row['readyAssertion']!=f'authorized:{authority}:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('Head administration assertion or owner changed.')
    if administration['screenshots']!=[f'artifacts/head-administration-{branch}-{engine}.png' for branch in
            ('setup','policy','migration','membership','departure') for engine in engines]:
        raise ValueError('Head administration checkpoint allocation changed.')

    if source_members.get('/members/security/identities')!='system-administrator':
        raise ValueError('System identity source authority changed.')
    if system_identity_prepared!={('member:/members/security/identities',profile) for profile in member_profiles}:
        raise ValueError('System identity profiles changed.')
    for row in system_identity['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System identity assertion or owner changed.')
    if system_identity['screenshots']!=[f'artifacts/system-identity-identity-{engine}.png' for engine in engines]:
        raise ValueError('System identity checkpoint allocation changed.')
    if source_members.get('/members/security/transfers')!='system-administrator':
        raise ValueError('System transfer source authority changed.')
    if system_transfer_prepared!={('member:/members/security/transfers',profile) for profile in member_profiles}:
        raise ValueError('System transfer profiles changed.')
    for row in system_transfer['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System transfer assertion or owner changed.')
    if system_transfer['screenshots']!=[f'artifacts/system-transfer-transfer-{engine}.png' for engine in engines]:
        raise ValueError('System transfer checkpoint allocation changed.')
    if source_members.get('/members/security/delivery')!='system-administrator':
        raise ValueError('System delivery source authority changed.')
    if system_delivery_prepared!={('member:/members/security/delivery',profile) for profile in member_profiles}:
        raise ValueError('System delivery profiles changed.')
    for row in system_delivery['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System delivery assertion or owner changed.')
    if system_delivery['screenshots']!=[f'artifacts/system-delivery-delivery-{engine}.png' for engine in engines]:
        raise ValueError('System delivery checkpoint allocation changed.')
    if source_members.get('/members/security/coordination')!='system-administrator':
        raise ValueError('System coordination source authority changed.')
    if system_coordination_prepared!={('member:/members/security/coordination',profile) for profile in member_profiles}:
        raise ValueError('System coordination profiles changed.')
    for row in system_coordination['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System coordination assertion or owner changed.')
    if system_coordination['screenshots']!=[f'artifacts/system-coordination-coordination-{engine}.png' for engine in engines]:
        raise ValueError('System coordination checkpoint allocation changed.')
    if source_members.get('/members/security/obligations')!='system-administrator':
        raise ValueError('System obligation source authority changed.')
    if system_obligation_prepared!={('member:/members/security/obligations',profile) for profile in member_profiles}:
        raise ValueError('System obligation profiles changed.')
    for row in system_obligation['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System obligation assertion or owner changed.')
    if system_obligation['screenshots']!=[f'artifacts/system-obligation-obligation-{engine}.png' for engine in engines]:
        raise ValueError('System obligation checkpoint allocation changed.')
    if source_members.get('/members/security/deadlines')!='system-administrator':
        raise ValueError('System deadline source authority changed.')
    if system_deadline_prepared!={('member:/members/security/deadlines',profile) for profile in member_profiles}:
        raise ValueError('System deadline profiles changed.')
    for row in system_deadline['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System deadline assertion or owner changed.')
    if system_deadline['screenshots']!=[f'artifacts/system-deadline-deadline-{engine}.png' for engine in engines]:
        raise ValueError('System deadline checkpoint allocation changed.')
    if source_members.get('/members/security/occupancy')!='system-administrator':
        raise ValueError('System occupancy source authority changed.')
    if system_occupancy_prepared!={('member:/members/security/occupancy',profile) for profile in member_profiles}:
        raise ValueError('System occupancy profiles changed.')
    for row in system_occupancy['cases']:
        if (row['readyAssertion']!='authorized:system-administrator:main-visible-and-connected'
                or row['resultAssertion']!='fixture-records-visible-layout-touch-focus'
                or row['owner']!=('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('System occupancy assertion or owner changed.')
    if system_occupancy['screenshots']!=[f'artifacts/system-occupancy-occupancy-{engine}.png' for engine in engines]:
        raise ValueError('System occupancy checkpoint allocation changed.')


def _validate_workbench_state_preparation(adapter: dict, prepared: set, remaining: set, tree: ast.Module) -> None:
    """Independently parse fixed state declarations and their extended profiles."""
    def function(name):
        found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
        if len(found) != 1:
            raise ValueError('Missing or duplicate state contract function.')
        return found[0]

    def assignment(nodes, name):
        found = [node.value for node in nodes if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name]
        if len(found) != 1:
            raise ValueError('Missing or duplicate state declaration.')
        return found[0]

    def same(node, expression):
        if ast.dump(node, include_attributes=False) != ast.dump(ast.parse(expression, mode='eval').body, include_attributes=False):
            raise ValueError('Unsupported state declaration syntax.')

    try:
        dynamic = ast.literal_eval(assignment(tree.body, 'DYNAMIC_ROUTES'))
        if dynamic != ('/rosters/{roster_week_id}', '/rosters/{roster_week_id}/adjustments'):
            raise ValueError('Dated route identity changed.')
        definitions = function('scenarios')
        nodes = assignment(definitions.body, 'states')
        if not isinstance(nodes, ast.Tuple) or len(nodes.elts) != 16:
            raise ValueError('Unexpected state declarations.')
        declared = {}
        for node in nodes.elts:
            if not isinstance(node, ast.Tuple) or len(node.elts) != 3:
                raise ValueError('Malformed state declaration.')
            route_node, state_node, extended_node = node.elts
            if isinstance(route_node, ast.Subscript):
                if not isinstance(route_node.value, ast.Name) or route_node.value.id != 'DYNAMIC_ROUTES':
                    raise ValueError('Unknown dynamic route declaration.')
                index = ast.literal_eval(route_node.slice)
                if type(index) is not int or index not in (0,1): raise ValueError('Invalid dynamic route index.')
                route = dynamic[index]
            else: route = ast.literal_eval(route_node)
            state, extended = ast.literal_eval(state_node), ast.literal_eval(extended_node)
            if type(route) is not str or type(state) is not str or type(extended) is not bool or state in declared:
                raise ValueError('Invalid or duplicate state.')
            declared[state] = (route, extended)
        same(assignment(definitions.body, 'flows'),
            'tuple(Scenario(f"state:{route}:{state}", "workbench", route, state, '
            'f"fixture:{state}", f"semantic:{state}", extended) for route, state, extended in states)')
        profiles = function('required_profiles')
        extended = [node for node in profiles.body if isinstance(node, ast.If)
                    and ast.dump(node.test) == ast.dump(ast.parse('scenario.extended', mode='eval').body)]
        if len(extended) != 1 or len(extended[0].body) != 1 or extended[0].orelse:
            raise ValueError('Unsupported extended profile allocation.')
        same(extended[0].body[0].value,
            'profiles.extend(f"{engine}:{size}:{variant}" for engine in ENGINES for size, variant in '
            '(("320x760", "default"), ("844x390", "default"), ("390x844", "text200"), ("390x844", "keyboard-proxy")))')
    except (TypeError, SyntaxError, AttributeError, IndexError) as error:
        raise ValueError('Malformed state source declarations.') from error
    if set(declared) != {'empty','populated','draft-saved','draft-dirty','draft-conflict','published','withdrawn',
            'replacement','vacancy','receipt','filter','editor','import-preview','restore-confirmation','success','failure'}:
        raise ValueError('State handler identities changed.')
    expected = set()
    for state, (route, extended) in declared.items():
        variants = [('390x844','default')]
        if extended: variants += [('320x760','default'),('844x390','default'),('390x844','text200'),('390x844','keyboard-proxy')]
        expected.update((f'state:{route}:{state}', f'{engine}:{size}:{variant}')
            for engine in ('chromium','webkit') for size,variant in variants)
    if prepared != expected or any(name.startswith('state:') for name, _ in remaining):
        raise ValueError('State allocation differs from contract.')
    for row in adapter['cases']:
        state = row['scenarioId'].rsplit(':',1)[1]
        if (row['readyAssertion'] != 'fixture:' + state or row['resultAssertion'] != 'semantic:' + state
                or row['owner'] != ('nicegui-chromium' if row['profileId'].startswith('chromium:') else 'workbench-webkit')):
            raise ValueError('State assertions or owner changed.')
    captures = [f'artifacts/state-{state}-{engine}.png'
        for state in sorted(declared, key=lambda state: f'state:{declared[state][0]}:{state}') for engine in ('chromium','webkit')]
    if adapter['screenshots'] != captures:
        raise ValueError('State checkpoint screenshot allocation changed.')


def _validate_workbench_preparation(adapter: dict, prepared: set, remaining: set,
        full_profiles: set, default_profiles: set, tree: ast.Module, source_root: Path) -> None:
    """Read literal source declarations without importing the application/runner."""
    def declaration(nodes, name):
        values = [node.value for node in nodes if isinstance(node, ast.Assign)
            and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name]
        if len(values) != 1:
            raise ValueError("Missing or duplicate Workbench declaration.")
        return values[0]

    def function(name):
        values = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
        if len(values) != 1:
            raise ValueError("Missing or duplicate Workbench contract function.")
        return values[0]

    def require_ast(actual, source):
        expected = ast.parse(source, mode="eval").body
        if ast.dump(actual, include_attributes=False) != ast.dump(expected, include_attributes=False):
            raise ValueError("Unsupported Workbench contract declaration.")

    try:
        catalog = ast.parse((source_root / "nicegui_app/ui/page_catalog.py").read_text(encoding="utf-8-sig"))
        pages = declaration(catalog.body, "PAGE_DEFINITIONS")
        if not isinstance(pages, ast.Tuple):
            raise ValueError("Unsupported Workbench page catalog.")
        routes = []
        for page in pages.elts:
            if (not isinstance(page, ast.Call) or not isinstance(page.func, ast.Name)
                    or page.func.id != "PageDefinition" or page.args
                    or any(keyword.arg is None for keyword in page.keywords)):
                raise ValueError("Unsupported Workbench page declaration.")
            values = [keyword.value for keyword in page.keywords if keyword.arg == "route"]
            if len(values) != 1:
                raise ValueError("Missing or duplicate Workbench page route.")
            routes.append(ast.literal_eval(values[0]))
        supplemental = ast.literal_eval(declaration(tree.body, "SUPPLEMENTAL_ROUTES"))
        if type(supplemental) is not tuple:
            raise ValueError("Unsupported supplemental route declaration.")
        routes.extend(supplemental)
        if (len(routes) != 15 or len(set(routes)) != 15
                or any(type(route) is not str or not route.startswith("/") or "{" in route for route in routes)):
            raise ValueError("Workbench routes differ from the fixed allocation.")
        redirects_node = declaration(tree.body, "REDIRECTS")
        if not isinstance(redirects_node, ast.Dict) or any(key is None for key in redirects_node.keys):
            raise ValueError("Unsupported redirect declaration.")
        redirect_keys = [ast.literal_eval(key) for key in redirects_node.keys]
        redirects = ast.literal_eval(redirects_node)
        if (len(redirect_keys) != 3 or len(set(redirect_keys)) != 3
                or any(type(key) is not str or not key.startswith("/") for key in redirect_keys)
                or any(type(value) is not str or value not in routes for value in redirects.values())):
            raise ValueError("Workbench redirects differ from the fixed allocation.")
        base_function = function("base_routes")
        body = base_function.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body = body[1:]
        if len(body) != 1 or not isinstance(body[0], ast.Return):
            raise ValueError("Unsupported base route composition.")
        require_ast(body[0].value,
            "tuple(dict.fromkeys((*[page.route for page in PAGE_DEFINITIONS], *SUPPLEMENTAL_ROUTES)))")
        definitions = function("scenarios")
        require_ast(declaration(definitions.body, "base"),
            'tuple(Scenario(f"page:{route}", "workbench", route, "ready", '
            '"main-visible-and-connected", "layout-touch-focus") for route in base_routes())')
        require_ast(declaration(definitions.body, "aliases"),
            'tuple(Scenario(f"redirect:{route}", "workbench", route, "redirect", '
            '"main-visible-and-connected", f"location:{target}") for route, target in REDIRECTS.items())')
        profiles = function("required_profiles")
        require_ast(declaration(profiles.body, "full"),
            '(scenario.id.startswith(("page:", "public:")) or scenario.id == "viewer:valid" '
            'or (scenario.id.startswith("member:") and "{" not in scenario.route))')
        require_ast(declaration(profiles.body, "sizes"), 'VIEWPORTS if full else ((390, 844),)')
        require_ast(declaration(profiles.body, "variants"),
            '("dark", "english", "text200", "reduced", "forced") if full else ()')
    except (TypeError, SyntaxError) as error:
        raise ValueError("Malformed Workbench source declaration.") from error
    expected = {(f"page:{route}", profile) for route in routes for profile in full_profiles}
    expected |= {(f"redirect:{route}", profile) for route in redirects for profile in default_profiles}
    if prepared != expected or any(name.startswith(("page:", "redirect:")) for name, _ in remaining):
        raise ValueError("Prepared Workbench allocation differs from source routes/profiles.")
    for row in adapter["cases"]:
        kind, route = row["scenarioId"].split(":", 1)
        result = "layout-touch-focus" if kind == "page" else "location:" + redirects[route]
        owner = "nicegui-chromium" if row["profileId"].startswith("chromium:") else "workbench-webkit"
        if (row["readyAssertion"] != "main-visible-and-connected" or row["resultAssertion"] != result
                or row["owner"] != owner):
            raise ValueError("Prepared Workbench assertions or fragment ownership changed.")
    captures = [f"artifacts/page-{route.strip('/').replace('/', '-') or 'home'}-{engine}.png"
        for route in sorted(routes) for engine in ("chromium", "webkit")]
    if adapter["screenshots"] != captures:
        raise ValueError("Prepared Workbench capture allocation changed.")


def _retained_general_tool_images(general):
    """Mirror Profile.general_tool_keys without importing native profile APIs.

    The retained reader checks admitted manifest meaning, not current material
    clearance. Only named executable roles enter its observed-image whitelist.
    """
    if type(general) is not dict or set(general) not in (
            {'chrome', 'pnpm'}, {'chrome', 'pnpm', 'syntheticGit'}):
        raise ValueError('Unexpected general verification tool roles.')
    roots = []
    for role, value in general.items():
        _evidence_keys(value, {'path', 'sha256', 'tree'})
        image = _evidence_path(value['path']); checksum = _evidence_digest(value['sha256'])
        tree = value['tree']; _evidence_keys(tree, {'root', 'files'})
        root = _evidence_path(tree['root'])
        if image == root or not image.is_relative_to(root):
            raise ValueError('General tool executable escapes its declared tree.')
        if any(root.is_relative_to(other) or other.is_relative_to(root) for other in roots):
            raise ValueError('General tool distribution roots overlap.')
        roots.append(root)
        if type(tree['files']) is not list or not tree['files']:
            raise ValueError('Missing general tool distribution inventory.')
        files = {}
        for row in tree['files']:
            _evidence_keys(row, {'path', 'sha256'})
            name = _evidence_name(row['path']); key = name.casefold()
            if key in files:
                raise ValueError('Duplicate general tool distribution member.')
            files[key] = _evidence_digest(row['sha256'])
        if files.get(image.relative_to(root).as_posix().casefold()) != checksum:
            raise ValueError('General tool executable is missing or changed in its inventory.')
    images = [general['chrome']]
    if Path(general['chrome']['path']).suffix.lower() != '.exe':
        raise ValueError('General Chrome role requires its native image.')
    pnpm = general['pnpm']; suffix = Path(pnpm['path']).suffix.lower()
    if suffix == '.exe':
        images.append(pnpm)
    elif suffix not in ('.js', '.cjs', '.mjs'):
        raise ValueError('General pnpm role requires its native or direct JS entrypoint.')
    if 'syntheticGit' in general:
        if Path(general['syntheticGit']['path']).suffix.lower() != '.exe':
            raise ValueError('General synthetic Git role requires its native image.')
        images.append(general['syntheticGit'])
    return images

def validate_retained_general_evidence(payload: object, *, source_root: Path | None = None) -> None:
    """Recheck retained bytes at consumption; this is not full release acceptance.

    Kept separate from the existing gate declaration/status contract so the
    running producer can check its gates before sealing the evidence package.
    The typed local branch reobserves its admitted local Git tag. It never
    launches an application or installer, or accesses a remote repository.
    """
    validate_completed_gates(payload)
    if (payload.get("status") != "pass" or payload.get("failure") is not None
            or payload.get("evidencePreservationFailure") is not None):
        raise ValueError("Retained general verification did not finish successfully.")
    source = _evidence_path(str(source_root or GATE_MANIFEST_PATH.parent.parent))
    selected = None
    if 'localReleaseProfile' in payload:
        from scripts.local_release_evidence import parse_local_profile
        selected = parse_local_profile(payload['localReleaseProfile'])
        admitted = payload.get('admittedSource', {})
        if (selected.source_root != str(source) or selected.commit != admitted.get('head')
                or selected.fingerprint != admitted.get('fingerprint') or admitted.get('status') != ''
                or payload.get('plannedReleaseTag') != selected.tag
                or payload.get('immutableReleaseReference') != 'refs/tags/' + selected.tag):
            raise ValueError('General local profile/source/reference differs.')
    elif str(payload.get('plannedReleaseTag', '')).startswith('local-'):
        raise ValueError('Local reference requires its explicit typed source proof.')
    validate_acceptance_preparation_metadata(payload.get("acceptanceAllocation"), source_root=source)
    evidence = payload.get("generalEvidence")
    _evidence_keys(evidence, {"root", "rawRoot", "manifest", "sha256", "files"})
    root = _evidence_path(evidence["root"])
    raw = _evidence_path(evidence["rawRoot"])
    manifest_path = _evidence_path(evidence["manifest"])
    if (raw != root / "raw" or manifest_path != root / "manifest.json"
            or root.is_relative_to(source) or source.is_relative_to(root)
            or not raw.is_dir() or type(evidence["files"]) is not int or evidence["files"] < 1):
        raise ValueError("Invalid retained evidence allocation.")
    manifest = _evidence_json(manifest_path, _evidence_digest(evidence["sha256"]))
    _evidence_keys(manifest, {"schemaVersion", "files"})
    if (type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != 1
            or not isinstance(manifest["files"], list) or len(manifest["files"]) != evidence["files"]):
        raise ValueError("Invalid retained evidence inventory.")
    inventory = {}
    for row in manifest["files"]:
        _evidence_keys(row, {"path", "bytes", "sha256"})
        name = _evidence_name(row["path"])
        key = name.casefold()
        if key in inventory or type(row["bytes"]) is not int or row["bytes"] < 0:
            raise ValueError("Duplicate or malformed evidence entry.")
        path = _evidence_path(str(raw / name))
        if (not path.is_file() or path.stat().st_size != row["bytes"]
                or _evidence_hash(path) != _evidence_digest(row["sha256"])):
            raise ValueError("Missing or changed retained evidence.")
        inventory[key] = row
    actual = set()
    def inventory_error(error):
        raise ValueError('Retained general inventory could not be completely observed.') from error
    for current, directories, files in os.walk(raw, followlinks=False, onerror=inventory_error):
        for name in directories:
            _evidence_path(str(Path(current) / name))
        for name in files:
            path = _evidence_path(str(Path(current) / name))
            key = path.relative_to(raw).as_posix().casefold()
            if key in actual:
                raise ValueError("Duplicate retained evidence file.")
            actual.add(key)
    if actual != set(inventory):
        raise ValueError("Unknown or missing retained evidence file.")
    if {item.name for item in root.iterdir()} != {"raw", "manifest.json", "release-report.json"}:
        raise ValueError("Unknown or missing evidence package entry.")
    retained_report = _evidence_path(str(root / "release-report.json"))
    if _evidence_json(retained_report, _evidence_hash(retained_report)) != payload:
        raise ValueError("Retained report differs from the consumed report.")

    def referenced(row):
        _evidence_keys(row, {"path", "bytes", "sha256"})
        if inventory.get(_evidence_name(row["path"]).casefold()) != row:
            raise ValueError("Unbound retained artifact reference.")
        return raw / row["path"]

    allocation_row = payload.get("acceptanceAllocationEvidence")
    allocation_path = referenced(allocation_row)
    if allocation_row["path"] != "bindings/acceptance-allocation.json":
        raise ValueError("Acceptance allocation uses a different retained artifact.")
    retained_allocation = _evidence_json(allocation_path, allocation_row["sha256"])

    def identical_json(actual, expected):
        if type(actual) is not type(expected):
            return False
        if isinstance(expected, dict):
            return actual.keys() == expected.keys() and all(identical_json(actual[key], item)
                for key, item in expected.items())
        if isinstance(expected, list):
            return len(actual) == len(expected) and all(identical_json(left, right)
                for left, right in zip(actual, expected))
        return actual == expected

    # This preserves every producer-validated allocation row, not just its
    # summary. It is retained preparation evidence, not a second policy owner
    # or independently completed mobile acceptance.
    if not identical_json(payload["acceptanceAllocation"], retained_allocation):
        raise ValueError("Acceptance allocation differs from retained producer evidence.")

    runtime_hash = _evidence_digest(payload.get("runtimeManifestSha256"))
    _evidence_path(payload.get("runtimeManifest"))
    runtime_row = inventory.get("bindings/runtime-manifest.json")
    if runtime_row is None or runtime_row["sha256"] != runtime_hash:
        raise ValueError("Missing runtime manifest binding.")
    runtime = _evidence_json(referenced(runtime_row), runtime_hash)
    if not isinstance(runtime, dict) or type(runtime.get("schemaVersion")) is not int or runtime["schemaVersion"] != 2:
        raise ValueError("General evidence requires its admitted runtime binding.")
    runtime_fields = {"schemaVersion", "source", "tools", "assets", "childImages",
                      "browserRoot", "workerTree", "generalTools", "toolchain"}
    if "layoutQualification" in runtime:
        runtime_fields.add("layoutQualification")
        layout = runtime["layoutQualification"]
        _evidence_keys(layout, {"path", "sha256"})
        _evidence_digest(layout["sha256"])
        if ("syntheticGit" not in runtime["generalTools"]
                or _evidence_path(layout["path"]).is_relative_to(source)):
            raise ValueError("Layout qualification role or source separation differs.")
    _evidence_keys(runtime, runtime_fields)
    _evidence_keys(runtime["tools"], {"basePython", "python", "node", "git", "playwrightNode",
                                      "chromium", "webkit", "deno"})
    _evidence_keys(runtime["assets"], {"playwrightDriver", "vue"})
    general_images = _retained_general_tool_images(runtime["generalTools"])
    _evidence_keys(runtime["tools"]["python"], {"path", "sha256"})
    execution = payload.get("generalExecution")
    # Expected arguments come from the admitted interpreter, source and original
    # run allocation, never from the submitted argv or a retained-copy path.
    expected_pytest = full_pytest_command(runtime["tools"]["python"].get("path"), execution)
    scratch = _evidence_path(execution["scratchRoot"])
    if (execution != general_execution_allocation(source, scratch, root.name)
            or root.is_relative_to(scratch) or scratch.is_relative_to(root)):
        raise ValueError("General execution differs from its retained run identity.")
    # This rebinds the preserved admitted manifest, not the current installed
    # runtime. Tree/tool qualification remains with the existing runtime profile
    # and security scopes; no installed component is executed or recertified here.
    admitted = payload.get("admittedSource")
    _evidence_keys(admitted, {"head", "status", "fingerprint", "files"})
    if (not isinstance(admitted["head"], str) or re.fullmatch(r"[0-9a-f]{40}", admitted["head"]) is None
            or admitted["head"] != payload.get("sourceCommit") or admitted["status"] != ""
            or type(admitted["files"]) is not int or admitted["files"] < 1
            or admitted != payload.get("postVerificationAdmittedSource")):
        raise ValueError("Changed or incomplete admitted source.")
    _evidence_digest(admitted["fingerprint"])
    runtime_source = runtime.get("source")
    _evidence_keys(runtime_source, {"root", "head", "fingerprint"})
    if (_evidence_path(runtime_source["root"]) != source or runtime_source["head"] != admitted["head"]
            or runtime_source["fingerprint"] != admitted["fingerprint"]):
        raise ValueError("Runtime/source binding differs.")
    source_fields = {key: payload.get(key) for key in (
        "sourceFingerprint", "sourceFileCount", "sourceCommit", "sourceTree", "sourceDirty")}
    if source_fields.get("sourceDirty") is not False or payload.get("postVerificationSource") != source_fields:
        raise ValueError("Changed release source binding.")

    def producers(bindings, *, required=None):
        if not isinstance(bindings, dict) or (required is not None and set(bindings) != required):
            raise ValueError("Missing producer bindings.")
        seen = set()
        for name, checksum in bindings.items():
            # Producers use str(Path(...)) on Windows; retained artifact names
            # remain canonical slash-only, but source names accept either native
            # separator after rejecting traversal/drive syntax in the same way.
            normalized = _evidence_name(name.replace("\\", "/") if isinstance(name, str) else name)
            key = normalized.casefold()
            if key in seen or _evidence_hash(_evidence_path(str(source / normalized))) != _evidence_digest(checksum):
                raise ValueError("Changed or duplicate producer binding.")
            seen.add(key)

    producers(payload.get("producerBindings"), required={"scripts/verify_release_candidate.py",
        "scripts/verification_profile.py", "scripts/verification_process.py", "scripts/verification_closure.py", "scripts/release-gates.json"})
    images = {}
    tools = runtime.get("tools")
    children = runtime.get("childImages")
    general = runtime.get("generalTools")
    if not isinstance(tools, dict) or not isinstance(children, list) or not isinstance(general, dict):
        raise ValueError("Missing runtime image bindings.")
    image_rows = list(tools.values()) + children + general_images
    for image in image_rows:
        if not isinstance(image, dict):
            raise ValueError("Invalid runtime image binding.")
        key = str(_evidence_path(image.get("path"))).casefold()
        if key in images:
            raise ValueError("Duplicate runtime image binding.")
        images[key] = _evidence_digest(image.get("sha256"))
    protected = [_evidence_path(payload['runtimeManifest']), _evidence_path(runtime['browserRoot']),
        _evidence_path(tools['python']['path']).parent.parent]
    protected.extend(_evidence_path(image['path']).parent for image in image_rows)
    for asset in runtime['assets'].values():
        _evidence_keys(asset, {'path', 'sha256'})
        protected.append(_evidence_path(asset['path']).parent)
    if 'layoutQualification' in runtime:
        protected.append(_evidence_path(runtime['layoutQualification']['path']).parent)
    for tool in general.values():
        if not isinstance(tool, dict) or not isinstance(tool.get('tree'), dict):
            raise ValueError('Missing immutable general-tool allocation.')
        protected.append(_evidence_path(tool['tree'].get('root')))
    if any(path.is_relative_to(scratch) or scratch.is_relative_to(path) for path in protected):
        raise ValueError('General execution scratch overlaps immutable runtime inputs.')

    def closure(value):
        if (not isinstance(value, dict) or value.get("allExited") is not True
                or value.get("captureError") is not None or not isinstance(value.get("mechanism"), str)
                or not value["mechanism"] or not isinstance(value.get("identities"), list) or not value["identities"]):
            raise ValueError("Missing successful owned-process closure.")
        seen = set()
        for image in value["identities"]:
            if not isinstance(image, dict):
                raise ValueError("Invalid observed process.")
            pid, created = image.get("pid"), image.get("creationTime")
            if type(pid) is not int or pid < 1 or type(created) is not int or created < 1 or (pid, created) in seen:
                raise ValueError("Invalid or duplicate observed process.")
            seen.add((pid, created))
            if images.get(str(_evidence_path(image.get("executable"))).casefold()) != _evidence_digest(image.get("sha256")):
                raise ValueError("Observed process is outside its runtime binding.")

    def outputs(rows, *, required):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Missing retained output references.")
        names = set()
        for row in rows:
            referenced(row)
            if row["path"].casefold() in names:
                raise ValueError("Duplicate retained output reference.")
            names.add(row["path"].casefold())
        if not {name.casefold() for name in required} <= names:
            raise ValueError("Missing required retained output.")

    def command(record):
        if (type(record.get("exitCode")) is not int or record["exitCode"] != 0
                or not isinstance(record.get("command"), list) or not record["command"]
                or any(not isinstance(arg, str) or not arg for arg in record["command"])):
            raise ValueError("Missing successful command identity.")
        closure(record.get("closure"))

    for check in payload["checks"]:
        command(check)
        if check["name"] == "automated_test_suite" and check["command"] != expected_pytest:
            raise ValueError("Full pytest command differs from its fixed execution allocation.")
        if check['name'] == 'cloudflare_gateway_tests' and check['command'] != [
                str(_evidence_path(runtime['tools']['deno']['path'])), 'test',
                '--junit-path=' + str(Path(execution['workspace']) / 'logs' / 'cloudflare-gateway.xml'),
                'cloudflare/roster_viewer/worker_gateway_test.js']:
            raise ValueError('Worker command differs from its complete JUnit allocation.')
        if check.get("source") != source_fields or check.get("runtimeManifestSha256") != runtime_hash:
            raise ValueError("Gate source/runtime binding differs.")
        producers(check.get("producerBindings"))
        command_producers = {}
        for argument in check["command"]:
            if argument.endswith((".py", ".js", ".mjs")):
                candidate = Path(argument)
                candidate = _evidence_path(str(candidate if candidate.is_absolute() else source / candidate))
                if candidate.is_file():
                    if not candidate.is_relative_to(source):
                        raise ValueError("Gate producer escapes its admitted source.")
                    command_producers[candidate.relative_to(source).as_posix().casefold()] = _evidence_hash(candidate)
        supplied_producers = {name.replace("\\", "/").casefold(): checksum
                              for name, checksum in check["producerBindings"].items()}
        if supplied_producers != command_producers:
            raise ValueError("Gate command and producer bindings differ.")
        prefix = "gates/" + check["name"] + "/"
        configuration = check.get('outputConfiguration')
        if type(configuration) is not dict or set(configuration) != {'progress'} or type(configuration['progress']) is not bool:
            raise ValueError('Missing gate output configuration.')
        if check['name'] != 'verify_nicegui_ui' and configuration['progress']:
            raise ValueError('Progress capture belongs only to the UI gate.')
        def gate_json(name):
            row = inventory.get((prefix + name).casefold())
            if row is None:
                raise ValueError('Missing allocated gate artifact.')
            return _evidence_json(referenced(row), row['sha256'])
        allocated = general_gate_output_allocation(check['name'], source,
            progress=configuration['progress'], read_json=gate_json)
        required = {prefix + name for name in ('stdout.txt', 'stderr.txt', 'closure.json', *allocated)}
        outputs(check.get('outputs'), required=required)
        allowed = required | ({prefix + 'failure.png'} if check['name'] in
            ('verify_nicegui_write_pipeline', 'verify_nicegui_partial_backup') else set())
        if {row['path'] for row in check['outputs']} - allowed:
            raise ValueError('Unallocated gate artifact reference.')
        validate_dependency_output_inventory(check['name'],inventory,prefix,allowed)
        def gate_bytes(name):
            row=inventory.get((prefix+name).casefold())
            if row is None:raise ValueError('Missing gate artifact.')
            path=referenced(row);data=path.read_bytes()
            if hashlib.sha256(data).hexdigest()!=row['sha256'] or _evidence_hash(path)!=row['sha256']:
                raise ValueError('Gate artifact changed while reading.')
            return data
        dependency_options = {}
        if check['name'] in ('security_gates', 'dependency_integrity'):
            python = runtime['tools']['python']['path']; pnpm = general['pnpm']['path']
            from scripts.pipfree_verification import integrity_command
            integrity = integrity_command(runtime['tools']['basePython']['path'],source,runtime['toolchain']['kit']['root'],
                scratch,Path(execution['workspace'])/'logs/gates/dependency_integrity/toolchain-verification',Path(python).parent.parent)
            expected_command = (integrity if check['name'] == 'dependency_integrity'
                else [python, '-X', 'utf8', 'scripts/run_security_checks.py'])
            if check['command'] != expected_command:
                raise ValueError('Retained dependency gate command differs from its allocation.')
            dependency_options['dependency_binding'] = dict(source=check['source'], runtimeManifestSha256=runtime_hash,
                python=python,basePython=runtime['tools']['basePython']['path'],toolchain=runtime['toolchain'],
                targetPythonRoot=str(Path(python).parent.parent),integrityCommand=integrity,
                securityEvidenceRoot=str(Path(execution['workspace'])/'logs/gates/security_gates/official-osv'),
                worker=dict(prefix=([pnpm] if Path(pnpm).suffix.lower() == '.exe'
                    else [runtime['tools']['node']['path'], pnpm]), sha256=general['pnpm']['sha256']))
        if check['name']=='automated_test_suite':
            dependency_options['execution_binding']=dict(runtimeManifestSha256=runtime_hash,runtime=runtime,
                compilerRoot=str(Path(execution['workspace'])/'logs/gates/automated_test_suite'))
        validate_general_gate_contents(check['name'],source,gate_bytes, **dependency_options)
        if check['name'] in ('verify_nicegui_ui', 'verify_nicegui_mobile'):
            for row in gate_json('capture-index.json')['files']:
                retained = inventory[(prefix + row['path']).casefold()]
                if row['sha256'] != retained['sha256'] or row['bytes'] != retained['bytes']:
                    raise ValueError('Capture index differs from retained bytes.')
        retained_closure = inventory[prefix + "closure.json"]
        if _evidence_json(referenced(retained_closure), retained_closure["sha256"]) != check["closure"]:
            raise ValueError("Gate closure differs from retained evidence.")
    observations = payload.get("toolObservations")
    _evidence_keys(observations, {"git", "pytest", "deno"})
    for name, record in observations.items():
        if not isinstance(record, dict):
            raise ValueError("Invalid tool observation.")
        command(record)
        prefix = "tools/" + name + "/"
        outputs(record.get("outputs"), required={prefix + "stdout.txt", prefix + "stderr.txt", prefix + "closure.json"})
        row = inventory[prefix + "closure.json"]
        if _evidence_json(referenced(row), row["sha256"]) != record["closure"]:
            raise ValueError("Tool closure differs from retained evidence.")
    owned = payload.get("ownedProcessClosures")
    if not isinstance(owned, list) or not owned:
        raise ValueError("Missing owned server closure evidence.")
    owned_names = set()
    for row in owned:
        path = referenced(row)
        if row["path"].casefold() in owned_names:
            raise ValueError("Duplicate owned server closure evidence.")
        owned_names.add(row["path"].casefold())
        closure(_evidence_json(path, row["sha256"]))
    required_owned = {name for name in inventory if name.startswith("phases/") and name.endswith(".closure.json")}
    required_owned.update(name for name in inventory if name.startswith("gates/rc31_theme_control_browser/")
                          and name.endswith(".closure.json"))
    if owned_names != required_owned or not {"phases/normal/server-console.log.closure.json",
            "phases/partial-backup/server-console.log.closure.json",
            "phases/unified-access/admin/server-console.log.closure.json",
            "phases/unified-access/guest/server-console.log.closure.json"} <= owned_names:
        raise ValueError("Incomplete owned server closure allocation.")
    # The producer has already applied each questionnaire consumer. Recheck its
    # preserved source/runtime/producer and explicit output references here.
    groups = {"availability_profile_controls": "controls", "availability_python_validator": "validator",
              "availability_component_contracts": "component", "availability_questionnaire_matrix": "form"}
    controls_check = next(check for check in payload["checks"] if check["name"] == "availability_profile_controls")
    controls_path = _evidence_path(controls_check.get("evidencePath"))
    controls_hash = _evidence_digest(controls_check.get("evidenceSha256"))
    if re.fullmatch(r'release-[0-9a-f]{10}-controls', controls_path.parent.name) is None:
        raise ValueError('Questionnaire child run identity differs from general allocation.')
    child_prefix = controls_path.parent.name.removesuffix('-controls')
    child_profile = SimpleNamespace(SOURCE=source, BASE_PYTHON=_evidence_path(tools['basePython']['path']),
        manifest=_evidence_path(payload['runtimeManifest']))
    linked = {}
    for check in payload["checks"]:
        if check["name"] not in groups:
            continue
        path = _evidence_path(check.get("evidencePath"))
        checksum = _evidence_digest(check.get("evidenceSha256"))
        result = _evidence_json(path, checksum)
        if (not isinstance(result, dict) or result.get("status") != "PASS" or result.get("group") != groups[check["name"]]
                or type(result.get("schemaVersion")) is not int or result["schemaVersion"] != 1
                or path.name != "RESULT.json" or result.get("runId") != path.parent.name
                or result['runId'] != child_prefix + '-' + groups[check['name']]
                or path.parent.parent != root.parent
                or _evidence_path(result.get('scratch')) != scratch / result['runId']
                or _evidence_path(result.get("evidence")) != path.parent
                or _evidence_path(result.get("cwd")) != source
                or result.get("runtimeManifestSha256") != runtime_hash
                or result.get("sourceBefore") != admitted or result.get("sourceAfter") != admitted
                or result.get("failure") is not None):
            raise ValueError("Questionnaire evidence binding differs.")
        form_local=selected if result['group']=='form' else None
        if result.get('localReleaseProfile')!=(form_local.document() if form_local is not None else None):
            raise ValueError('Questionnaire local scope differs from its coordinator.')
        if check['command'] != completion_command(child_profile, result['group'], scratch,
                root.parent, result['runId'], controls_path,local_profile=form_local):
            raise ValueError('Questionnaire command differs from its original execution allocation.')
        linked[path] = checksum
        if result["group"] == "controls":
            if "controls" in result:
                raise ValueError("Controls evidence cannot depend on another controls run.")
        else:
            controls = result.get("controls")
            _evidence_keys(controls, {"path", "sha256"})
            if (_evidence_path(controls["path"]) != controls_path
                    or _evidence_digest(controls["sha256"]) != controls_hash):
                raise ValueError("Questionnaire result refers to different isolation controls.")
        command(result)
        if not result.get("producerBindings"):
            raise ValueError("Missing questionnaire producer binding.")
        producers(result.get("producerBindings"))
        rows = result.get("outputs")
        if not isinstance(rows, list) or not rows:
            raise ValueError("Missing questionnaire outputs.")
        seen = set()
        names = set()
        for row in rows:
            _evidence_keys(row, {"path", "sha256"})
            output = _evidence_path(row["path"])
            key = str(output).casefold()
            if key in seen or not output.is_relative_to(path.parent) or _evidence_hash(output) != _evidence_digest(row["sha256"]):
                raise ValueError("Changed or escaping questionnaire output.")
            seen.add(key)
            names.add(output.relative_to(path.parent).as_posix())
            linked[output] = row["sha256"]
        if names != set(QUESTIONNAIRE_GENERAL_OUTPUTS[result["group"]]):
            raise ValueError("Missing, additional or aliased questionnaire output allocation.")
        if result['group']=='form':
            journey_path=_evidence_path(str(path.parent/'journey/report.json'))
            journey=_evidence_json(journey_path,linked[journey_path])
            if form_local is None:
                if type(journey) is not dict or journey.get('status')!='PASS':
                    raise ValueError('Questionnaire journey is not a completed report.')
                validate_interface_sound_form_cohort(journey,source)
            else:
                from scripts.verification_profile import Profile
                from scripts.local_release_evidence import validate_profile_for_cohort
                from scripts.verify_availability_collection import complete_local
                actual_profile=Profile(Path(payload['runtimeManifest']),source)
                validate_profile_for_cohort(form_local.document(),actual_profile,admitted)
                if (type(journey) is not dict or journey.get('status') not in ('PASS','HUMAN_REQUIRED_PENDING')
                        or not complete_local(journey,form_local)):
                    raise ValueError('Local questionnaire journey has missing non-audio obligations.')
    # Recheck the manifest and every file after parsing all linked records.
    if _evidence_hash(manifest_path) != evidence["sha256"]:
        raise ValueError("Evidence manifest changed during consumption.")
    for row in inventory.values():
        if _evidence_hash(_evidence_path(str(raw / row["path"]))) != row["sha256"]:
            raise ValueError("Retained evidence changed during consumption.")
    for path, checksum in linked.items():
        if _evidence_hash(_evidence_path(str(path))) != checksum:
            raise ValueError("Linked questionnaire evidence changed during consumption.")
    validate_acceptance_preparation_metadata(payload["acceptanceAllocation"], source_root=source)


COMPLETION_GROUPS = ('first-use', 'member-timezone', 'member-withdrawal', 'mobile-acceptance', 'teacher-reader', 'teacher-cold-resource', 'internal-lifetime-resource')
COMPLETION_PRODUCERS = ('scripts/verify_release_candidate.py', 'scripts/verify_update.py', 'scripts/verify_questionnaire_release.py',
    'scripts/local_route_acceptance.py', 'scripts/verify_local_feature_routes.py', 'scripts/local_release_evidence.py',
    'scripts/local_audio_evidence.py', 'scripts/verify_availability_collection.py', 'nicegui_app/release_evidence.py',
    'scripts/verification_profile.py', 'scripts/verification_process.py', 'scripts/verification_closure.py', 'nicegui_app/release_gates.py',
    'scripts/mobile_evidence_collector.py', 'scripts/mobile_verification_contract.py',
    'scripts/release_gate_contract.ps1', 'scripts/deploy_windows_release.ps1',
    'scripts/deploy_cloudflare_worker.ps1', 'scripts/windows_first_bundle.ps1',
    'scripts/teacher_reader_acceptance.py', 'scripts/teacher_reader_evidence.py',
    'scripts/verify_teacher_reader.py', 'scripts/teacher_reader_fixture_origin.py',
    'scripts/verify_teacher_resource.py', 'scripts/teacher_resource_evidence.py',
    'scripts/internal_lifetime_contract.py', 'scripts/internal_lifetime_origin.py', 'scripts/verify_internal_lifetime.py',
    'scripts/windows_installer_bootstrap.ps1')


def completion_command(profile, group, scratch_root, evidence_root, run_id, controls, *, local_profile=None):
    if group not in (*COMPLETION_GROUPS, 'controls', 'validator', 'component', 'form', 'local-feature-routes'):
        raise ValueError('Unallocated release child.')
    if re.fullmatch('[a-z0-9-]{1,40}', run_id) is None:raise ValueError('Invalid release child identity.')
    command=[str(profile.BASE_PYTHON), '-I', '-S', '-B', '-X', 'utf8',
        str(profile.SOURCE/'scripts/verify_questionnaire_release.py'), '--source', str(profile.SOURCE),
        '--runtime-manifest', str(profile.manifest), '--scratch-root', str(scratch_root),
        '--evidence-root', str(evidence_root), '--run-id', run_id, '--group', group]
    if group!='controls':command.extend(('--control-result', str(controls)))
    if local_profile is not None:
        from scripts.local_release_evidence import LocalReleaseProfile
        if group not in ('form','mobile-acceptance') or type(local_profile) is not LocalReleaseProfile:
            raise ValueError('Typed local audio allocation is limited to form/mobile.')
        command.extend(('--local-tag',local_profile.tag))
    return command


def _completion_files(root):
    """Enumerate physical retained files; never turn a scan refusal into absence."""
    root=_evidence_path(str(root));files_found=[]
    def traversal_error(error):raise error
    for current, dirs, files in os.walk(root, followlinks=False,onerror=traversal_error):
        for name in dirs:_evidence_path(str(Path(current)/name))
        for name in files:files_found.append(_evidence_path(str(Path(current)/name)))
    if len(files_found)!=len({str(path).casefold() for path in files_found}):raise ValueError('Duplicate completion artifact.')
    return files_found


def completion_inventory(root):
    """Hash only retained evidence; scratch and credentials have no allocation here."""
    root=_evidence_path(str(root));rows=[]
    for path in _completion_files(root):
        relative=path.relative_to(root).as_posix()
        if relative not in ('report.json','manifest.json'):
            rows.append(dict(path=relative,bytes=path.stat().st_size,sha256=_evidence_hash(path)))
    return {'schemaVersion':1,'files':sorted(rows,key=lambda row:row['path'])}


def _completion_closure(value, profile):
    from scripts.verification_closure import owned_process_closure_valid
    if not owned_process_closure_valid(value):
        raise ValueError('Incomplete successful owned-process closure.')
    profile.check_images(value['identities'])


def _completion_child(path, group, profile, admitted, controls, *, local_profile=None):
    """Re-run the selected retained consumer, not merely its wrapper's green status."""
    from scripts import verify_questionnaire_release as launcher
    path=_evidence_path(str(path));checksum=_evidence_hash(path);result=_evidence_json(path,checksum)
    evidence=path.parent;scratch=_evidence_path(result.get('scratch'))
    if (result.get('group')!=group or result.get('status')!='PASS' or result.get('failure') is not None
            or type(result.get('exitCode')) is not int or result['exitCode']!=0
            or result.get('sourceBefore')!=admitted or result.get('sourceAfter')!=admitted
            or result.get('runtimeManifest')!=str(profile.manifest)
            or result.get('runtimeManifestSha256')!=profile.manifest_hash
            or result.get('producerBindings')!=launcher.producer_bindings(profile)
            or result.get('runId')!=evidence.name or result.get('evidence')!=str(evidence)
            or result.get('cwd')!=str(profile.SOURCE) or path.name!='RESULT.json'
            or result.get('command')!=launcher.command(profile,group,scratch,evidence)):
        raise ValueError('Release child source/runtime/command binding differs.')
    if (group=='controls' and 'controls' in result) or (group!='controls' and result.get('controls')!=controls):
        raise ValueError('Release child uses different isolation controls.')
    _completion_closure(result.get('closure'),profile)
    start_path=evidence/'START.json';start=_evidence_json(start_path,_evidence_hash(start_path))
    start_keys={'schemaVersion','group','runId','status','scope','sourceBefore','runtimeManifest',
        'runtimeManifestSha256','producerBindings','scratch','evidence','command','environmentKeys','cwd'}
    if group!='controls':start_keys.add('controls')
    if local_profile is not None:
        from scripts.local_release_evidence import LocalReleaseProfile
        if group not in ('form','mobile-acceptance') or type(local_profile) is not LocalReleaseProfile or start.get('localReleaseProfile')!=local_profile.document():
            raise ValueError('Local form child has different source allocation.' if group=='form'
                else 'Local mobile child has different source allocation.')
        start_keys.add('localReleaseProfile')
    _evidence_keys(start,start_keys)
    scope='coherent-mobile-not-complete-release-acceptance' if group=='mobile-acceptance' else 'synthetic-functional-not-security-or-release-acceptance'
    environment_keys=start.get('environmentKeys')
    if (type(start.get('schemaVersion')) is not int or start['schemaVersion']!=1 or start.get('scope')!=scope
            or type(environment_keys) is not list or not environment_keys
            or any(type(key) is not str or not key for key in environment_keys)
            or environment_keys!=sorted(set(environment_keys))):
        raise ValueError('Invalid release child start schema.')
    if (start.get('status')!='RUNNING' or set(result)!=set(start)|{'outputs','exitCode','failure','closure','sourceAfter'}
            or type(result.get('schemaVersion')) is not int
            or any(result.get(key)!=value for key,value in start.items() if key!='status')):
        raise ValueError('Release child differs from its start binding.')
    config_path=evidence/'RUN_CONFIG.json';config=_evidence_json(config_path,_evidence_hash(config_path))
    if config!=dict(source=str(profile.SOURCE),manifest=str(profile.manifest),manifestSha256=profile.manifest_hash,
            scratch=str(scratch),evidence=str(evidence),profileSha256=_evidence_hash(profile.SOURCE/'scripts/verification_profile.py'),
            processSha256=_evidence_hash(profile.SOURCE/'scripts/verification_process.py')):
        raise ValueError('Release child configuration differs.')
    outputs=launcher.producer_output(group,profile,scratch,evidence,admitted)
    if result.get('outputs')!=outputs:raise ValueError('Incomplete or changed release child outputs.')
    expected={str(path),str(start_path),str(config_path)}|{row['path'] for row in outputs}
    actual={str(p) for p in _completion_files(evidence)}
    if actual!=expected:raise ValueError('Unknown or missing release child artifact.')
    if _evidence_hash(path)!=checksum:raise ValueError('Release child changed during consumption.')
    return result


def validate_release_completion(root, profile):
    """Validate a single coordinated technical run; never authorize live activation."""
    from scripts import verify_questionnaire_release as launcher
    profile.verify_inputs()
    root=_evidence_path(str(root));path=root/'report.json';report_hash=_evidence_hash(path)
    value=_evidence_json(path,report_hash)
    local = value.get('localReleaseProfile')
    local_keys = {'localReleaseProfile', 'localReleaseLink'} if local is not None else set()
    selected_local = None
    _evidence_keys(value,{'schemaVersion','status','completeReleaseAcceptance','scope','runId','evidence','scratch',
        'source','runtimeManifest','runtimeManifestSha256','producerBindings','general','controls','children',
        'failure','sourceAfter','generalSourceAfter','manifestSha256','externalPrerequisites','featureRoutes'} | local_keys)
    if local is not None:
        from scripts.local_release_evidence import LOCAL_SCOPE, LATER_EXTERNAL, validate_profile_for_cohort
        selected_local = validate_profile_for_cohort(local, profile, value['source'])
    expected_scope = LOCAL_SCOPE if local is not None else 'coherent-technical-evidence-not-production-authorization'
    expected_external = list(LATER_EXTERNAL) if local is not None else ['qualified-security-scopes','real-host','human','operational-authorization']
    if (type(value['schemaVersion']) is not int or value['schemaVersion']!=1 or value['status']!='PASS'
            or value['completeReleaseAcceptance']!='NOT_ACCEPTED' or value['failure'] is not None
            or value['scope']!=expected_scope or value['externalPrerequisites']!=expected_external
            or value['runId']!=root.name or re.fullmatch('release-complete-[0-9a-f]{32}',root.name) is None
            or value['evidence']!=str(root) or value['runtimeManifest']!=str(profile.manifest)
            or value['runtimeManifestSha256']!=profile.manifest_hash
            or value['producerBindings']!={name:_evidence_hash(profile.SOURCE/name) for name in COMPLETION_PRODUCERS}):
        raise ValueError('Invalid completed release evidence binding.')
    scratch=_evidence_path(value['scratch'])
    from scripts.verification_profile import disjoint
    disjoint(profile.SOURCE,scratch,root);profile.protect_runtime(scratch,root)
    if scratch.name!=root.name:raise ValueError('Completion scratch identity differs.')
    manifest_path=root/'manifest.json';manifest=_evidence_json(manifest_path,_evidence_digest(value['manifestSha256']))
    _evidence_keys(manifest,{'schemaVersion','files'})
    if type(manifest['schemaVersion']) is not int or manifest['schemaVersion']!=1 or type(manifest['files']) is not list:
        raise ValueError('Invalid completion manifest schema.')
    for row in manifest['files']:
        _evidence_keys(row,{'path','bytes','sha256'})
        _evidence_name(row['path']);_evidence_digest(row['sha256'])
        if type(row['bytes']) is not int or row['bytes']<0:raise ValueError('Invalid completion artifact size.')
    if manifest!=completion_inventory(root):raise ValueError('Missing, additional or tampered completion artifacts.')
    _evidence_keys(value['general'],{'path','sha256'})
    general_path=_evidence_path(value['general']['path']);general=_evidence_json(general_path,_evidence_digest(value['general']['sha256']))
    disjoint(root,general_path.parent,scratch)
    validate_retained_general_evidence(general,source_root=profile.SOURCE)
    admitted=general['admittedSource']
    if (value['source']!=admitted or value['sourceAfter']!=admitted or admitted['status']
            or general['runtimeManifest']!=str(profile.manifest) or general['runtimeManifestSha256']!=profile.manifest_hash
            or value['generalSourceAfter']!=general['postVerificationSource']):
        raise ValueError('General and child cohorts differ.')
    if general.get('localReleaseProfile') != local:
        raise ValueError('General/completion evidence profile substitution.')
    profile.assert_source(admitted)
    # These are different fingerprint algorithms: join through admittedSource.
    check=next(row for row in general['checks'] if row['name']=='availability_profile_controls')
    expected_controls={'path':check['evidencePath'],'sha256':check['evidenceSha256']}
    if value['controls']!=expected_controls or launcher.require_controls(Path(check['evidencePath']),profile,admitted)!=expected_controls:
        raise ValueError('Completion controls are not the general run controls.')
    group_names={'availability_profile_controls':'controls','availability_python_validator':'validator',
        'availability_component_contracts':'component','availability_questionnaire_matrix':'form'}
    for gate in general['checks']:
        if gate['name'] not in group_names:continue
        child_path=_evidence_path(gate['evidencePath']);group=group_names[gate['name']]
        form_local=selected_local if group=='form' else None
        child=_completion_child(child_path,group,profile,admitted,expected_controls,local_profile=form_local)
        child_scratch=_evidence_path(child['scratch'])
        if gate['command']!=completion_command(profile,group,child_scratch.parent,child_path.parent.parent,child['runId'],check['evidencePath'],local_profile=form_local):
            raise ValueError('General child dispatch differs from its bound launcher.')
    rows=value['children']
    if type(rows) is not list or [row.get('group') for row in rows]!=list(COMPLETION_GROUPS):
        raise ValueError('Missing, duplicate or reordered completion child.')
    required=set()
    for index,(group,row) in enumerate(zip(COMPLETION_GROUPS,rows)):
        _evidence_keys(row,{'group','command','exitCode','closure','result','stdout','stderr','closurePath'})
        leaf=root/'children'/group;child_scratch=scratch/'children'/group
        child_local=selected_local if group=='mobile-acceptance' else None
        prefix=f'dispatch/{index:02d}-{group}'
        expected_names={'stdout':prefix+'.stdout.txt','stderr':prefix+'.stderr.txt','closurePath':prefix+'.closure.json'}
        if (type(row['exitCode']) is not int or row['exitCode']!=0
                or row['command']!=completion_command(profile,group,scratch/'children',root/'children',group,check['evidencePath'],local_profile=child_local)
                or any(row[key]!=name for key,name in expected_names.items())):
            raise ValueError('Completion dispatch identity differs.')
        _completion_closure(row['closure'],profile)
        if _evidence_json(root/row['closurePath'],_evidence_hash(root/row['closurePath']))!=row['closure']:
            raise ValueError('Completion closure artifact differs.')
        _evidence_keys(row['result'],{'path','sha256'})
        if row['result']['path']!=str(leaf/'RESULT.json') or row['result']['sha256']!=_evidence_hash(leaf/'RESULT.json'):
            raise ValueError('Completion result reference differs.')
        child=_completion_child(leaf/'RESULT.json',group,profile,admitted,expected_controls,local_profile=child_local)
        if child['scratch']!=str(child_scratch):raise ValueError('Child scratch differs from dispatch.')
        required.update(expected_names.values())
        required.update(p.relative_to(root).as_posix() for p in _completion_files(leaf))
    # Keep the seven original groups and legacy grids unchanged. New routes have
    # a separate fixed browser/service child, never a metadata-only exemption.
    group, row = 'local-feature-routes', value['featureRoutes']
    _evidence_keys(row,{'group','command','exitCode','closure','result','stdout','stderr','closurePath'})
    prefix=f'dispatch/{len(COMPLETION_GROUPS):02d}-{group}'
    expected_names={'stdout':prefix+'.stdout.txt','stderr':prefix+'.stderr.txt','closurePath':prefix+'.closure.json'}
    leaf=root/'children'/group
    if (row['group'] != group or type(row['exitCode']) is not int or row['exitCode'] != 0
            or row['command'] != completion_command(profile,group,scratch/'children',root/'children',group,check['evidencePath'])
            or any(row[key] != name for key,name in expected_names.items())):
        raise ValueError('Feature-route fixed dispatch differs.')
    _completion_closure(row['closure'],profile)
    if _evidence_json(root/row['closurePath'],_evidence_hash(root/row['closurePath'])) != row['closure']:
        raise ValueError('Feature-route raw closure differs.')
    _evidence_keys(row['result'],{'path','sha256'})
    if row['result'] != {'path':str(leaf/'RESULT.json'),'sha256':_evidence_hash(leaf/'RESULT.json')}:
        raise ValueError('Feature-route result binding differs.')
    child=_completion_child(leaf/'RESULT.json',group,profile,admitted,expected_controls)
    if child['scratch'] != str(scratch/'children'/group):
        raise ValueError('Feature-route scratch differs.')
    required.update(expected_names.values())
    required.update(p.relative_to(root).as_posix() for p in _completion_files(leaf))
    # New role coverage is a fixed supplementary child, separate from the
    # original mobile/questionnaire counts. Reconsume its exact retained proof.
    from scripts.teacher_reader_acceptance import validate_browser_evidence
    teacher_root = root / 'children' / 'teacher-reader' / 'supplementary' / 'teacher-reader'
    teacher_path = teacher_root / 'report.json'
    teacher_report = _evidence_json(teacher_path, _evidence_hash(teacher_path))
    validate_browser_evidence(teacher_report, source=admitted,
        runtime={'path': str(profile.manifest), 'sha256': profile.manifest_hash}, controls=expected_controls,
        source_root=profile.SOURCE, evidence_root=teacher_root, allowed_images=profile.images)
    required.update(p.relative_to(root).as_posix() for p in _completion_files(teacher_root))
    if {row['path'] for row in manifest['files']}!=required:
        raise ValueError('Unallocated completion artifact.')
    if (_evidence_hash(path)!=report_hash or _evidence_hash(general_path)!=value['general']['sha256']
            or _evidence_hash(manifest_path)!=value['manifestSha256'] or manifest!=completion_inventory(root)):
        raise ValueError('Completion evidence changed while reading.')
    if local is not None:
        from scripts.local_release_evidence import technical_link
        if value['localReleaseLink'] != technical_link(value, profile):
            raise ValueError('Local technical linkage cannot promote installed readiness.')
    profile.verify_inputs()
    return value


def validate_installation_evidence(report_path, completion_path):
    """Read-only technical admission; host/human and live authorization stay separate."""
    from scripts.verification_profile import Profile, source_identity, reject_runtime_overrides
    reject_runtime_overrides(os.environ)
    source=_evidence_path(str(GATE_MANIFEST_PATH.parent.parent))
    report_path=_evidence_path(str(report_path));completion_path=_evidence_path(str(completion_path))
    if completion_path.name!='report.json':raise ValueError('Expected the exact completed cohort report.')
    report_hash=_evidence_hash(report_path);completion_hash=_evidence_hash(completion_path)
    report=_evidence_json(report_path,report_hash)
    if 'localReleaseProfile' in report:
        raise ValueError('LOCAL_RELEASE evidence cannot open Production installation; use the fixed local owner.')
    validate_retained_general_evidence(report,source_root=source)
    profile=Profile(_evidence_path(report['runtimeManifest']),source)
    profile.verify_inputs();profile.require_general_tools()
    if _evidence_path(sys.executable)!=profile.DEV_PYTHON:
        raise ValueError('Evidence admission must use the bound source application Python.')
    git_path=_evidence_path(str(profile.GIT))
    git_hash=_evidence_digest(profile.bindings[os.path.normcase(str(git_path))][1])
    if _evidence_hash(git_path)!=git_hash:
        raise ValueError('Installation Git image differs from its admitted binding.')
    before=source_identity(source,profile.GIT,profile.source_environment())
    profile.assert_source(before)
    if before!=report['admittedSource'] or before['status']:
        raise ValueError('Installation evidence differs from the current clean source.')
    completion=validate_release_completion(completion_path.parent,profile)
    # The logs/ report is an exact-byte mirror of the retained general report.
    # Return this same validated snapshot; callers must not reread a mutable file.
    if (completion['general']['sha256']!=report_hash or completion['source']!=before
            or completion['runtimeManifestSha256']!=profile.manifest_hash
            or completion['runtimeManifest']!=str(profile.manifest)):
        raise ValueError('Selected general report and completion cohort differ.')
    profile.verify_inputs()
    after=source_identity(source,profile.GIT,profile.source_environment())
    if (before!=after or _evidence_hash(report_path)!=report_hash
            or _evidence_hash(completion_path)!=completion_hash or _evidence_hash(git_path)!=git_hash):
        raise ValueError('Admission source or evidence changed during consumption.')
    return report, dict(status='TECHNICAL_EVIDENCE_VERIFIED',path=str(completion_path),sha256=completion_hash,
        manifestSha256=completion['manifestSha256'],runId=completion['runId'],
        runtimeManifest=str(profile.manifest),runtimeManifestSha256=profile.manifest_hash,
        gitExecutable=dict(path=str(git_path),sha256=git_hash),
        sourceCommit=before['head'],admittedSourceFingerprint=before['fingerprint'],
        productionAuthorized=False,externalPrerequisites=completion['externalPrerequisites'])


def _installation_import_root():
    """Bind only this physical source for isolated, no-site evidence consumption."""
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.no_user_site
            and sys.flags.dont_write_bytecode):
        raise ValueError('Installation admission requires isolated no-site Python.')
    source=_evidence_path(str(GATE_MANIFEST_PATH.parent.parent))
    if _evidence_path(__file__)!=source/'nicegui_app'/'release_gates.py':
        raise ValueError('Installation reader source path differs.')
    sys.path.insert(0,str(source))


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate source-owned release gate evidence; no deployment.")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--completion-report", type=Path,
        help="Require the matching full technical cohort for installation admission.")
    args = parser.parse_args()
    try:
        completion=None
        if args.completion_report is not None:
            _installation_import_root()
            report,completion=validate_installation_evidence(args.report,args.completion_report)
        else:
            report = read_strict_json(args.report)
            validate_retained_general_evidence(report)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Release gate evidence is invalid.")
        return 1
    payload={"reportSchemaVersion": RELEASE_REPORT_SCHEMA_VERSION,
                      "requiredChecks": REQUIRED_CHECK_IDENTITIES, "gateManifest": GATE_MANIFEST_BINDING,
                      "report": report}
    if completion is not None:payload['completionEvidence']=completion
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
