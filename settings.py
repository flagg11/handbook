"""Read only local configuration data. Never execute shell scripts."""
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path

KEYS = {'HANDBOOK_' + k for k in (
    'HOST', 'PORT', 'AUTH_ENABLED', 'USER', 'PASSWORD', 'ALLOWED_HOSTS',
    'NO_BROWSER', 'READ_ONLY', 'BEHIND_PROXY', 'DB', 'CONFIG')} | {'TESSERACT_CMD'}


class ConfigError(ValueError):
    pass


def boolean(name, value):
    flag = value.strip().lower()
    if flag in ('1', 'true', 'yes', 'on'):
        return True
    if flag in ('0', 'false', 'no', 'off'):
        return False
    raise ConfigError(f'{name}: укажите true или false.')


def read_values(path):
    bat = path.suffix == '.bat'
    legacy = path.name != '.env'
    values = {}
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except UnicodeError:
        raise ConfigError(f'{path.name}: сохраните в UTF-8 или перенесите настройки вручную в .env.') from None
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        def invalid():
            raise ConfigError(f'{path.name}, строка {n}: перенесите настройки в .env в формате ИМЯ=значение. '
                              'Сложные сценарии переименуйте после ручного переноса.')
        if bat:
            line = line.removeprefix('@').lstrip()
            if re.fullmatch(r'(?i)echo\s+off|rem(?:\s.*)?|::.*', line):
                continue
            if not re.match(r'(?i)^set\s+', line) or any(c in line for c in '%!^'):
                invalid()
            line = line[3:].lstrip()
            if line.startswith('"') and line.endswith('"') and line.count('"') == 2:
                line = line[1:-1]
            elif any(c in line for c in '&|<>"()') or raw.endswith((' ', '\t')):
                invalid()
        else:
            line = re.sub(r'^export\s+', '', line)
        key, sep, val = line.partition('=')
        if bat:
            key = key.upper()
        else:
            key, val = key.strip(), val.strip()
        if not sep or not re.fullmatch(r'[A-Za-z_]\w*', key):
            invalid()
        if not bat:
            quoted = val.startswith(("'", '"'))
            if legacy and (any(c in val for c in '$\x60\\') or
                           (not quoted and re.search(r'[\s;&|<>()]', val))):
                invalid()
            if quoted:
                if len(val) < 2 or val[-1] != val[0] or (legacy and val[0] in val[1:-1]):
                    invalid()
                val = val[1:-1]
        if key in KEYS:
            values[key] = val
        elif legacy or key.startswith('HANDBOOK_'):
            invalid()
    return values


def exclusive(path, data):
    with open(path, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(data)


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    allowed: set
    auth: bool
    user: str
    password: str = field(repr=False)
    no_browser: bool
    read_only: bool = False
    behind_proxy: bool = False

    @property
    def network(self):
        return self.host not in ('127.0.0.1', 'localhost', '::1')


def load(root, environ=None):
    env = os.environ if environ is None else environ
    target = root / '.env'
    old = {}
    sources = []
    for name in ('handbook.env', 'handbook.env.bat'):
        path = root / name
        if path.is_file():
            vals = read_values(path)
            if any(k in old and old[k] != v for k, v in vals.items()):
                raise ConfigError('Старые настройки различаются. Перенесите их в .env и переименуйте старые файлы.')
            old.update(vals)
            sources.append(path)
    local = read_values(target) if target.exists() else {}
    cfg = {**old, **local, **{k: env[k] for k in KEYS if k in env}}
    host = (cfg.get('HANDBOOK_HOST', '').strip() or '127.0.0.1').lower()
    if not re.fullmatch(r'[\w.:-]+', host) or (':' in host and host.count(':') < 2):
        raise ConfigError('HANDBOOK_HOST: укажите IP или имя без протокола и порта.')
    port = cfg.get('HANDBOOK_PORT', '').strip() or '5000'
    if not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
        raise ConfigError('HANDBOOK_PORT: требуется число от 1 до 65535.')
    proxy = boolean('HANDBOOK_BEHIND_PROXY', cfg.get('HANDBOOK_BEHIND_PROXY','0'))
    auth = cfg.get('HANDBOOK_AUTH_ENABLED')
    password = cfg.get('HANDBOOK_PASSWORD', '')
    user = cfg.get('HANDBOOK_USER', 'handbook' if auth is None else '').strip()
    if auth is None:
        enabled = bool(password or cfg.get('HANDBOOK_USER') or old.get('HANDBOOK_PASSWORD')
                       or local.get('HANDBOOK_PASSWORD'))
        if not enabled and (proxy or host not in ('localhost','127.0.0.1','::1')):
            raise ConfigError('Для сети явно задайте HANDBOOK_AUTH_ENABLED=false или настройте вход.')
    else:
        enabled = boolean('HANDBOOK_AUTH_ENABLED', auth)
    if enabled and (not password.strip() or not user or ':' in user):
        raise ConfigError('Для входа задайте HANDBOOK_USER без двоеточия и HANDBOOK_PASSWORD.')
    allowed = {x.strip().lower() for x in cfg.get('HANDBOOK_ALLOWED_HOSTS','').split(',') if x.strip()}
    if host not in ('0.0.0.0', '::'):
        allowed.add(f'[{host}]' if ':' in host else host)
    elif not allowed:
        try:
            allowed.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
        except OSError:
            pass
    result = Settings(host, int(port), allowed, enabled, user, password,
                      boolean('HANDBOOK_NO_BROWSER', cfg.get('HANDBOOK_NO_BROWSER','0')),
                      boolean('HANDBOOK_READ_ONLY', cfg.get('HANDBOOK_READ_ONLY','0')), proxy)
    if sources and not target.exists():
        for path in sources:
            backup = root / (path.name + '.bak')
            if not backup.exists():
                exclusive(backup, path.read_bytes())
        text = ''.join(f'{k}="{v}"\n' for k,v in old.items())
        exclusive(target, text.encode('utf-8'))
        print('Настройки перенесены в .env. Старые файлы и резервные копии сохранены.')
    for key in ('HANDBOOK_DB', 'HANDBOOK_CONFIG', 'TESSERACT_CMD'):
        if cfg.get(key):
            value = cfg[key]
            if key != 'TESSERACT_CMD' or '/' in value or '\\' in value:
                value = str(root / value)
            env[key] = value
        else:
            env.pop(key, None)
    return result
