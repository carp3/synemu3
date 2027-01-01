# SPDX-License-Identifier: GPL-2.0-or-later
"""The I2C page: which chips of i2c_chips/ are on, and their values (i2c.py)."""
import json, os, sys, threading, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path: sys.path.insert(0, ROOT)
import hostipc, i2c

LOCK = threading.Lock()                          # one change of config/i2c.json at a time


def running():
    """{chip: {value: now}} as i2c.py last wrote it; {} if it has ended"""
    if silent(): return {}
    try:
        with open(os.path.join(hostipc.OUT, 'i2c_state.json')) as f: return json.load(f)
    except (OSError, ValueError): return {}


def silent():
    """i2c.py renews the date of its file every second while it runs"""
    try: return time.time() - os.path.getmtime(os.path.join(hostipc.OUT, 'i2c_state.json')) > 5
    except OSError: return False


def names(conf):
    """the chips there are, and those fitted more than once ("name:text")"""
    files = os.listdir(os.path.join(ROOT, 'i2c_chips'))
    found = {f[:-3].split('.')[0] for f in files if f.endswith('.py') and not f.startswith('_')}
    return sorted(found | set(conf))


def describe(name, value, options, now):
    kind = 'switch' if isinstance(value.default, bool) else 'whole' if isinstance(value.default, int) else 'number'
    return {'name': name, 'label': value.label or name, 'kind': kind, 'low': value.low, 'high': value.high, 'unit': value.unit,
            'default': value.default, 'start': value.parse(options[name]) if name in options else value.default,
            'now': (now or {}).get(name), 'read_only': value.read_only, 'at_start': value.at_start, 'choices': list(value.choices.items())}


def chip(name, options, now):
    """Options that are no values stay here: one can be a password."""
    kind, _, text = name.partition(':')
    try:
        cls = i2c.module(kind).CHIP
        bus, addr = options.get('bus', cls.bus), options.get('addr', cls.addr)
        return {'name': name, 'title': (cls.title or kind) + (f' ({text})' if text else ''), 'about': cls.about,
                'where': None if bus is None or addr is None else f'bus {bus}, address {int(str(addr), 0):#04x}',
                'running': now is not None, 'values': [describe(n, v, options, now) for n, v in cls.values.items()]}
    except Exception as e:                       # a chip's file can hold anything
        return {'name': name, 'title': name, 'about': '', 'where': None, 'running': now is not None, 'values': [],
                'error': f'{type(e).__name__}: {e}'}


def state(unit_on):
    try: conf = i2c.saved()
    except (OSError, ValueError) as e: return {'chips': [], 'unit_on': unit_on, 'restart_needed': False, 'stopped': False, 'error': f'config/i2c.json: {e}'}
    now = running() if unit_on else {}; on = i2c.config(conf)
    chips = [{**chip(name, conf.get(name, {}), now.get(name)), 'on': name in on}
             for name in names(conf) if name != 'passthrough' or name in conf]    # the base class of real chips
    changed = any(v['at_start'] and c['running'] and v['now'] != v['start'] for c in chips for v in c['values'])
    return {'chips': chips, 'unit_on': unit_on, 'restart_needed': unit_on and changed,
            'stopped': unit_on and bool(on) and silent(), 'error': ''}


# chips that only the board model has (run.py OMAP5_I2C_PRESET)
BUILT_IN = {(3, 0x15): 'Display link', (4, 0x20): 'Camera chip'}


def transfers():
    """what SYNC reads and writes: i2c.py writes the table as long as somebody asks for it"""
    try:
        with open(os.path.join(hostipc.OUT, 'i2c_watch'), 'w'): pass
        path = os.path.join(hostipc.OUT, 'i2c_log.json'); at = os.path.getmtime(path)
        with open(path) as f: rows = json.load(f)
    except (OSError, ValueError): return {'rows': [], 'at': 0}
    if time.time() - at > 5: return {'rows': [], 'at': 0}
    try: conf = i2c.saved()
    except (OSError, ValueError): conf = {}
    titles = dict(BUILT_IN); on = i2c.config(conf)
    for name in sorted(names(conf), key=lambda n: n in on):                      # the chip that is on counts
        try: cls = i2c.module(name.partition(':')[0]).CHIP
        except Exception: continue
        options = conf.get(name, {}); bus, addr = options.get('bus', cls.bus), options.get('addr', cls.addr)
        if bus is not None and addr is not None: titles[bus, int(str(addr), 0)] = cls.title or name
    return {'rows': [{**r, 'chip': titles.get((r['bus'], r['addr']), '')} for r in rows], 'at': at}


def parsed(cls, wanted):
    """the values, checked; ValueError"""
    if not isinstance(wanted, dict) or not wanted: raise ValueError('Nothing to change.')
    for name in wanted:
        if name not in cls.values or cls.values[name].read_only: raise ValueError(f'{name} cannot be set.')
    try: return {name: cls.values[name].parse(value) for name, value in wanted.items()}
    except ValueError as e: raise ValueError(f'Not set: {e}.') from None


def save(conf, name):
    """checks that the unit can start with it"""
    try: i2c.load(i2c.config(conf))
    except TypeError:                            # an option without a default is missing
        raise ValueError(f'Add the settings of {name} to config/i2c.json first; i2c_chips/{name.partition(":")[0]} explains them.') from None
    except ValueError as e: raise ValueError(f'Not saved: {e}') from None
    with open(i2c.FILE + '.new', 'w') as f: json.dump(conf, f, indent=2); f.write('\n')
    os.replace(i2c.FILE + '.new', i2c.FILE)


def change(req):
    """{"chip": name} and one of {"on": bool}, {"now": {value: ...}} (until the unit stops), {"start": {value: ...}} (saved)"""
    name = req.get('chip') if isinstance(req, dict) else None
    with LOCK:
        conf = i2c.saved()
        if name not in names(conf): raise ValueError('There is no such chip.')
        cls = i2c.module(name.partition(':')[0]).CHIP
        if 'now' in req:
            if name not in running(): raise ValueError('This chip is not running.')
            lines = ''.join(f'{name} {n} {str(v).lower()}\n' for n, v in parsed(cls, req['now']).items())
            with open(os.path.join(hostipc.OUT, 'i2c_set'), 'a') as f: f.write(lines)
            return
        options = dict(conf.get(name, {}))
        if 'start' in req:
            for n, v in parsed(cls, req['start']).items():
                if v == cls.values[n].default: options.pop(n, None)
                else: options[n] = v
        elif isinstance(req.get('on'), bool):
            options.pop('enabled', None)
            if not req['on']: options['enabled'] = False
        else: raise ValueError('Nothing to change.')
        save({**conf, name: options}, name)
