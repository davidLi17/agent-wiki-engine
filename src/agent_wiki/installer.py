"""Network-free editable launchers, independent of package build tools."""
import os
from pathlib import Path
import shlex
import sys
from .engine import atomic_write
from .output import WikiError
from .hints import public_command

MARKER = 'agent-wiki managed launcher v1'


def install(bin_dir=None, force=False, status=False):
    folder = Path(bin_dir).expanduser().resolve() if bin_dir else Path.home() / '.local/bin'
    target = folder / ('agent-wiki.cmd' if os.name == 'nt' else 'agent-wiki')
    source = Path(__file__).resolve().parents[1]
    if os.name == 'nt':
        escape = lambda p: str(p).replace('%', '%%')
        content = ('@echo off\nsetlocal DisableDelayedExpansion\nrem ' + MARKER + '\n'
                   'set "PYTHONUTF8=1"\nset "PYTHONIOENCODING=utf-8"\nset "PYTHONDONTWRITEBYTECODE=1"\n'
                   'for /f "tokens=2 delims=:" %%a in (\'chcp\') do set "_wiki_cp=%%a"\n'
                   'chcp 65001 >nul\n'
                   'set "PYTHONPATH=' + escape(source) + ';%PYTHONPATH%"\n'
                   '"' + escape(sys.executable) + '" -B -m agent_wiki %*\n'
                   'set "_wiki_rc=%errorlevel%"\nchcp %_wiki_cp% >nul\nexit /b %_wiki_rc%\n')
    else:
        content = ('#!/bin/sh\n# ' + MARKER + '\nexport PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONDONTWRITEBYTECODE=1\n'
                   'export PYTHONPATH=' + shlex.quote(str(source)) + '${PYTHONPATH:+:"$PYTHONPATH"}\n'
                   'exec ' + shlex.quote(sys.executable) + ' -B -m agent_wiki "$@"\n')
    existing = target.read_text(encoding='utf-8') if target.is_file() else None
    installed = existing == content
    on_path = any(os.path.normcase(str(Path(p).expanduser().resolve())) == os.path.normcase(str(folder.resolve()))
                  for p in os.environ.get('PATH', '').split(os.pathsep) if p)
    if not status:
        if target.exists() and (existing is None or MARKER not in existing) and not force:
            raise WikiError('TARGET_CONFLICT', '命令入口已存在且不属于本工具。',
                            '先检查文件；确认可以覆盖后使用 --force。',
                            public_command(['install-bin', '--bin-dir', str(folder), '--force']))
        atomic_write(target, content)
        if os.name == 'nt':
            # cmd.exe expects CRLF. Keep all generated paths outside the repository.
            target.write_bytes(content.replace('\n', '\r\n').encode('utf-8'))
        else:
            target.chmod(target.stat().st_mode | 0o111)
        installed = True
    result = {'installed': installed, 'path': str(target), 'source': str(source), 'on_path': on_path}
    if status and not installed:
        result['hint'] = '命令入口缺失或与当前源码位置不一致，请重新安装。'
        result['next_command'] = public_command(['install-bin', '--bin-dir', str(folder)])
    if not on_path:
        result['hint'] = '将安装目录加入用户 PATH 后重新打开终端。'
        result['next_command'] = ("$env:Path = '" + str(folder).replace("'", "''") + ";' + $env:Path" if os.name == 'nt'
                                  else 'export PATH=' + shlex.quote(str(folder)) + ':"$PATH"')
    return result
