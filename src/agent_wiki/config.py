"""Four-level repository discovery without an engine checkout default."""
import json
import os
from pathlib import Path
from .output import WikiError
from .hints import public_command


def config_file():
    return Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'agent-wiki/config.json'


def read_config():
    path = config_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('expected object')
        return data
    except (OSError, ValueError) as exc:
        raise WikiError('CONFIG_MISSING', '本机配置无法读取：%s' % exc,
                        '重新绑定一个有效数据仓。', public_command(['use', '<path>'])) from exc


def valid_repo(path):
    return all((path / rel).is_file() for rel in ('CORE.md', 'INDEX.md', 'meta/policy.json'))


def discover(explicit=None):
    value = explicit or os.environ.get('AGENT_WIKI_REPO')
    if not value:
        value = read_config().get('repo')
    if value:
        path = Path(value).expanduser().resolve()
        if valid_repo(path):
            return path
    else:
        for path in (Path.cwd(), *Path.cwd().parents):
            if valid_repo(path):
                return path
    raise WikiError('REPO_NOT_FOUND', '未找到有效的数据仓。',
                    '使用 --repo、AGENT_WIKI_REPO 或 use 绑定含 CORE.md、INDEX.md、meta/policy.json 的数据仓。',
                    public_command(['use', '<path>']), {'path': str(value) if value else None})
