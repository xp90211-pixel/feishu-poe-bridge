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
DESCRIPTION = 'Feishu Poe Bridge daily logon listener v1'
NS = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
SETTINGS = {'MultipleInstancesPolicy':'IgnoreNew', 'DisallowStartIfOnBatteries':'false',
            'StopIfGoingOnBatteries':'false', 'AllowHardTerminate':'false',
            'StartWhenAvailable':'true', 'RunOnlyIfNetworkAvailable':'false',
            'AllowStartOnDemand':'true', 'Enabled':'true', 'Hidden':'false',
            'RunOnlyIfIdle':'false', 'WakeToRun':'false', 'ExecutionTimeLimit':'PT0S'}


def definition(root, sid):
    root = Path(root).resolve()
    require(isinstance(sid, str) and re.fullmatch(r'S-1-[0-9-]+', sid), 'DAILY_LOGON_USER_INVALID')
    task = ET.Element('Task', {'xmlns':NS, 'version':'1.2'})
    def node(parent, name, text=None):
        value = ET.SubElement(parent, name)
        value.text = text
        return value
    info = node(task, 'RegistrationInfo')
    node(info, 'Description', DESCRIPTION)
    trigger = node(node(task, 'Triggers'), 'LogonTrigger')
    node(trigger, 'Enabled', 'true'); node(trigger, 'ExecutionTimeLimit', 'PT0S')
    node(trigger, 'UserId', sid); node(trigger, 'Delay', 'PT5S')
    principal = node(node(task, 'Principals'), 'Principal')
    principal.set('id', 'CurrentUser')
    node(principal, 'UserId', sid); node(principal, 'LogonType', 'InteractiveToken')
    node(principal, 'RunLevel', 'LeastPrivilege')
    settings = node(task, 'Settings')
    for key, value in SETTINGS.items(): node(settings, key, value)
    actions = node(task, 'Actions'); actions.set('Context', 'CurrentUser')
    action = node(actions, 'Exec')
    node(action, 'Command', str(root / '.venv/Scripts/pythonw.exe'))
    node(action, 'Arguments', '-X utf8 "' + str(root / 'scripts/daily-login.py') + '" --scheduled')
    node(action, 'WorkingDirectory', str(root))
    return ET.tostring(task, encoding='unicode')


def matches(root, sid, xml, contract=None):
    """Check the actual registered principal, triggers, action and lifecycle limits."""
    if not isinstance(xml, str) or len(xml) > 65536:
        return False
    try:
        actual, expected = ET.fromstring(xml), ET.fromstring(definition(root, sid))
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
        if item is None or len(item) != 1: return False
    fields = ['RegistrationInfo/Description', 'Triggers/LogonTrigger/Enabled',
              'Triggers/LogonTrigger/UserId', 'Triggers/LogonTrigger/Delay', 'Triggers/LogonTrigger/ExecutionTimeLimit',
              'Principals/Principal/UserId', 'Principals/Principal/LogonType',
              'Principals/Principal/RunLevel', 'Actions/Exec/Command',
              'Actions/Exec/Arguments', 'Actions/Exec/WorkingDirectory']
    fields += ['Settings/'+key for key in SETTINGS if key != 'Enabled']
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
    if find(actual, 'Settings/RestartOnFailure') is not None: return False
    if find(actual, 'Principals/Principal/GroupId') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/Repetition') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/StartBoundary') is not None: return False
    if find(actual, 'Triggers/LogonTrigger/EndBoundary') is not None: return False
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
                                stderr=subprocess.PIPE, cwd=str(root), timeout=20,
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
    return value


def change(root, mode):
    before = invoke(root)
    require(not before['present'] or before['matches'], 'DAILY_LOGON_TASK_CONFLICT')
    if before['present'] and ((mode == 'Install' and before['enabled']) or (mode == 'Disable' and not before['enabled'])):
        return before
    payload = {'expected_xml':before.get('task_xml')}
    if mode == 'Install': payload['xml'] = definition(root, before['user_sid'])
    result = invoke(root, mode, payload)
    require(result['present'] and result['matches'], 'DAILY_LOGON_TASK_UNCONFIRMED')
    require(result['enabled'] is (mode != 'Disable'), 'DAILY_LOGON_TASK_UNCONFIRMED')
    return result
