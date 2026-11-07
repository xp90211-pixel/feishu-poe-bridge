"""One current-user, interactive, least-privilege Windows logon task."""
import json
import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

from .daily_store import require
from .domain import BridgeError

NAME = 'FeishuPoeBridgeDaily'
DESCRIPTION = 'Feishu Poe Bridge daily logon listener v4'
LEGACY_DESCRIPTION = 'Feishu Poe Bridge daily logon listener v1'
RESTART_INTERVAL, RESTART_COUNT = 'PT1M', '3'
TASK_CALL_TIMEOUT_SECONDS = 60
RECOVERY_BOUNDARY = '2026-01-01T00:00:00'
NS = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
SETTINGS = {'MultipleInstancesPolicy':'IgnoreNew', 'DisallowStartIfOnBatteries':'false',
            'StopIfGoingOnBatteries':'false', 'AllowHardTerminate':'false',
            'StartWhenAvailable':'true', 'RunOnlyIfNetworkAvailable':'false',
            'AllowStartOnDemand':'true', 'Enabled':'true', 'Hidden':'false',
            'RunOnlyIfIdle':'false', 'WakeToRun':'false', 'ExecutionTimeLimit':'PT0S',
            'Priority':'5'}


def definition(root, sid, *, revision=4, enabled=True):
    root = Path(root).resolve()
    require(isinstance(sid, str) and re.fullmatch(r'S-1-[0-9-]+', sid), 'DAILY_LOGON_USER_INVALID')
    task = ET.Element('Task', {'xmlns':NS, 'version':'1.2'})
    def node(parent, name, text=None):
        value = ET.SubElement(parent, name)
        value.text = text
        return value
    info = node(task, 'RegistrationInfo')
    require(revision in (1, 2, 3, 4), 'DAILY_LOGON_CONTRACT_INVALID')
    node(info, 'Description', f'Feishu Poe Bridge daily logon listener v{revision}')
    triggers = node(task, 'Triggers')
    trigger = node(triggers, 'LogonTrigger')
    node(trigger, 'Enabled', 'true'); node(trigger, 'ExecutionTimeLimit', 'PT0S')
    node(trigger, 'UserId', sid); node(trigger, 'Delay', 'PT5S')
    if revision >= 3:
        recovery = node(triggers, 'TimeTrigger')
        repeat = node(recovery, 'Repetition')
        node(repeat, 'Interval', 'PT1M'); node(repeat, 'StopAtDurationEnd', 'false')
        node(recovery, 'StartBoundary', RECOVERY_BOUNDARY)
        node(recovery, 'Enabled', 'true'); node(recovery, 'ExecutionTimeLimit', 'PT0S')
    principal = node(node(task, 'Principals'), 'Principal')
    principal.set('id', 'CurrentUser')
    node(principal, 'UserId', sid); node(principal, 'LogonType', 'InteractiveToken')
    node(principal, 'RunLevel', 'LeastPrivilege')
    settings = node(task, 'Settings')
    for key, value in SETTINGS.items():
        # Revisions 1-3 omitted Priority, whose Windows default is BelowNormal.
        # Keep their exact legacy identity; new workers inherit Normal from v4.
        if key == 'Priority' and revision < 4:
            value = '7'
        node(settings, key, str(enabled).lower() if key == 'Enabled' else value)
    if revision >= 2:
        restart = node(settings, 'RestartOnFailure')
        node(restart, 'Interval', RESTART_INTERVAL); node(restart, 'Count', RESTART_COUNT)
    actions = node(task, 'Actions'); actions.set('Context', 'CurrentUser')
    action = node(actions, 'Exec')
    node(action, 'Command', str(root / '.venv/Scripts/pythonw.exe'))
    node(action, 'Arguments', '-X utf8 "' + str(root / 'scripts/daily-login.py') + '" --scheduled')
    node(action, 'WorkingDirectory', str(root))
    return ET.tostring(task, encoding='unicode')


def matches(root, sid, xml, contract=None, *, revision=4):
    """Check the actual registered principal, triggers, action and lifecycle limits."""
    if not isinstance(xml, str) or len(xml) > 65536:
        return False
    try:
        actual, expected = ET.fromstring(xml), ET.fromstring(definition(root, sid, revision=revision))
    except (ET.ParseError, BridgeError):
        return False
    def find(tree, path):
        return tree.find('./' + '/'.join('{'+NS+'}'+part for part in path.split('/')))
    def text(tree, path):
        item = find(tree, path)
        return item.text if item is not None else None
    if actual.tag != '{'+NS+'}Task': return False
    for path in ('Triggers', 'Principals', 'Actions'):
        item = find(actual, path)
        if item is None or len(item) != (2 if path == 'Triggers' and revision >= 3 else 1): return False
    fields = ['RegistrationInfo/Description', 'Triggers/LogonTrigger/Enabled',
              'Triggers/LogonTrigger/UserId', 'Triggers/LogonTrigger/Delay', 'Triggers/LogonTrigger/ExecutionTimeLimit',
              'Principals/Principal/UserId', 'Principals/Principal/LogonType',
              'Principals/Principal/RunLevel', 'Actions/Exec/Command',
              'Actions/Exec/Arguments', 'Actions/Exec/WorkingDirectory']
    fields += ['Settings/'+key for key in SETTINGS if key != 'Enabled']
    if revision >= 3:
        fields += ['Triggers/TimeTrigger/'+key for key in ('StartBoundary','Enabled','ExecutionTimeLimit',
                   'Repetition/Interval','Repetition/StopAtDurationEnd')]
    contract = contract if type(contract) is dict else {}
    for path in fields:
        value, wanted = text(actual, path), text(expected, path)
        if value == wanted: continue
        # Scheduler omits default-valued XML fields and may serialize a trigger
        # user as DOMAIN\name. Read the typed COM property/resolved SID instead
        # of guessing defaults or treating account names as interchangeable.
        normalized_user = path in ('Triggers/LogonTrigger/UserId', 'Principals/Principal/UserId')
        if (value is not None and not normalized_user) or contract.get(path) != wanted: return False
    # Disabled is an allowed state of this same owned task, never a new identity.
    if (text(actual, 'Settings/Enabled') or contract.get('Settings/Enabled')) not in ('true', 'false'): return False
    actual_settings = find(actual, 'Settings')
    if actual_settings is None: return False
    if len(actual_settings.findall('{'+NS+'}Priority')) > 1: return False
    restarts = actual_settings.findall('{'+NS+'}RestartOnFailure')
    if revision == 1:
        if restarts: return False
    elif (len(restarts) != 1 or len(restarts[0]) != 2
          or text(actual, 'Settings/RestartOnFailure/Interval') != RESTART_INTERVAL
          or text(actual, 'Settings/RestartOnFailure/Count') != RESTART_COUNT): return False
    if find(actual, 'Principals/Principal/GroupId') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/Repetition') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/StartBoundary') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/EndBoundary') is not None: return False
    if revision >= 3:
        repeat = find(actual, 'Triggers/TimeTrigger/Repetition')
        if repeat is None: return False
        children = [item.tag for item in repeat]
        permitted = {'{'+NS+'}Interval', '{'+NS+'}StopAtDurationEnd'}
        # Windows omits false StopAtDurationEnd; the typed-property check
        # above remains mandatory. Do not accept Duration or duplicate fields.
        if len(children) != len(set(children)) or not set(children) <= permitted: return False
        if find(actual, 'Triggers/TimeTrigger/EndBoundary') is not None: return False
    return True


def invoke(root, mode='Inspect', payload=None):
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    require(mode in ('Inspect', 'Install', 'Disable', 'Run'), 'DAILY_LOGON_TASK_MODE_INVALID')
    root = Path(root).resolve()
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    helper = root / 'scripts/daily-logon-task.ps1'
    require(helper.is_file(), 'DAILY_LOGIN_RUNTIME_MISSING')
    try:
        result = subprocess.run([str(executable), '-NoProfile', '-NonInteractive', '-File', str(helper), '-Mode', mode],
                                input=json.dumps(payload or {}), encoding='utf-8', stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=str(root), timeout=TASK_CALL_TIMEOUT_SECONDS,
                                creationflags=subprocess.CREATE_NO_WINDOW, shell=False)
        value = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise BridgeError('DAILY_LOGON_TASK_UNAVAILABLE') from None
    require(type(value) is dict and value.get('ok') is True and result.returncode == 0,
            'DAILY_LOGON_TASK_ACCESS_DENIED' if isinstance(value, dict) and value.get('code') == 'ACCESS_DENIED'
            else 'DAILY_LOGON_TASK_UNCONFIRMED')
    require(type(value.get('present')) is bool and isinstance(value.get('user_sid'), str),
            'DAILY_LOGON_TASK_UNCONFIRMED')
    value['matches'] = value['present'] and matches(root, value['user_sid'], value.get('task_xml'), value.get('contract'))
    value['legacy_revision'] = next((revision for revision in (3, 2, 1) if value['present']
        and matches(root, value['user_sid'], value.get('task_xml'), value.get('contract'), revision=revision)), None)
    value['legacy_matches'] = value['legacy_revision'] is not None
    value['owned'] = value['matches'] or value['legacy_matches']
    return value


def change(root, mode):
    require(mode in ('Install', 'Upgrade', 'Disable', 'Run'), 'DAILY_LOGON_TASK_MODE_INVALID')
    before = invoke(root)
    require(not before['present'] or before.get('owned', before['matches']), 'DAILY_LOGON_TASK_CONFLICT')
    if mode in ('Upgrade', 'Run'):
        require(before['present'], 'DAILY_LOGON_TASK_MISSING')
    if mode == 'Run':
        require(before['matches'], 'DAILY_LOGON_TASK_UPGRADE_REQUIRED')
        require(before['enabled'], 'DAILY_LOGON_TASK_DISABLED')
    if before['present'] and ((mode == 'Install' and before['matches'] and before['enabled'])
                             or (mode == 'Upgrade' and before['matches'])
                             or (mode == 'Disable' and not before['enabled'])):
        return before
    payload = {'expected_xml':before.get('task_xml')}
    enabled = before['enabled'] if mode == 'Upgrade' else mode != 'Disable'
    if mode in ('Install', 'Upgrade'):
        payload['xml'] = definition(root, before['user_sid'], enabled=enabled)
    result = invoke(root, 'Install' if mode == 'Upgrade' else mode, payload)
    require(result['present'] and (result.get('owned', result['matches']) if mode == 'Disable' else result['matches']),
            'DAILY_LOGON_TASK_UNCONFIRMED')
    require(result['enabled'] is enabled, 'DAILY_LOGON_TASK_UNCONFIRMED')
    return result
