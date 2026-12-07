"""Shared command surface for people, automation and legacy scripts."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
from . import engine
from .config import config_file, discover, read_config, valid_repo
from .hints import parse_hint, parser_context, public_command
from .installer import install
from .output import WikiError, configure_streams, emit


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise WikiError('CLI_ARGS_MISSING' if 'required' in message else 'CLI_PARSE_ERROR', message)


def build_parser():
    parser = Parser(prog='agent-wiki', description='管理共享规则与技能；默认提交本次修改并同步客户端。', allow_abbrev=False)
    for name in ('repo', 'home', 'policy'):
        parser.add_argument('--' + name)
    parser.add_argument('--target-root', dest='home')
    parser.add_argument('--json', action='store_true', help='统一 JSON 输出')
    parser.add_argument('--text', action='store_true', help='可读文本输出')
    subs = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    def sub(parent, name, **kwargs):
        return parent.add_parser(name, allow_abbrev=False, **kwargs)
    sub(subs, 'init', help='初始化纯数据示例仓').add_argument('directory')
    sub(subs, 'use', help='查看或绑定默认数据仓').add_argument('directory', nargs='?')
    sub(subs, 'doctor', help='检查数据仓、规则和技能漂移')
    sub(subs, 'check', help='检查正文与暂存快照').add_argument('--staged', action='store_true')
    render = sub(subs, 'render', help='同步规则与托管技能')
    selection = render.add_mutually_exclusive_group()
    selection.add_argument('--client', default='all')
    selection.add_argument('--all', action='store_true')
    render.add_argument('--adopt', '--adopt-existing', dest='adopt', action='store_true')
    render.add_argument('--quiet', action='store_true')
    restore = sub(subs, 'restore', help='核验并还原接管备份')
    selection = restore.add_mutually_exclusive_group(required=True)
    selection.add_argument('--latest', action='store_true')
    selection.add_argument('--backup')
    rules = sub(subs, 'rule', help='管理有锚点的规则').add_subparsers(dest='action', required=True, parser_class=Parser)
    sub(rules, 'list')
    def mutation_options(p):
        p.add_argument('--message', '--commit')
        p.add_argument('--no-commit', action='store_true')
        p.add_argument('--no-render', action='store_true')
    def rule_upsert(p):
        for flag in ('file', 'anchor', 'title'):
            p.add_argument('--' + flag, required=True)
        body = p.add_mutually_exclusive_group(required=True)
        body.add_argument('--body')
        body.add_argument('--body-file')
        p.add_argument('--force-revive', action='store_true')
        mutation_options(p)
    rule_upsert(sub(rules, 'upsert'))
    rule_upsert(sub(subs, 'upsert', help='rule upsert 的别名'))
    retire = sub(rules, 'retire')
    retire.add_argument('--anchor', required=True)
    retire.add_argument('--replacement', required=True)
    retire.add_argument('--reason', default='')
    retire.add_argument('--forbidden-phrase', action='append', default=[])
    mutation_options(retire)
    terms = sub(subs, 'term', help='管理配置的术语词表').add_subparsers(dest='action', required=True, parser_class=Parser)
    sub(terms, 'list')
    sub(subs, 'term-list', help='term list 的别名')
    def term_upsert(p):
        p.add_argument('--term', required=True)
        body = p.add_mutually_exclusive_group(required=True)
        body.add_argument('--rule')
        body.add_argument('--rule-file')
        mutation_options(p)
    term_upsert(sub(terms, 'upsert'))
    term_upsert(sub(subs, 'term-upsert', help='term upsert 的别名'))
    preview = sub(subs, 'dream-preview', help='只读整理预览')
    preview.add_argument('--days', type=int, default=30)
    preview.add_argument('--output')
    sub(subs, 'sync-bundle', help='导出离线 Git bundle').add_argument('--out', required=True)
    installer = sub(subs, 'install-bin', help='零网络安装可编辑的命令入口')
    installer.add_argument('--bin-dir')
    installer.add_argument('--force', action='store_true')
    installer.add_argument('--status', action='store_true')
    return parser


def extract_global(argv):
    head, rest, index = [], [], 0
    flags = {'--json', '--text'}
    values = {'--repo', '--home', '--target-root', '--policy'}
    while index < len(argv):
        token = argv[index]
        key, equal, _ = token.partition('=')
        if key in flags or key in values:
            head.append(token)
            if key in values and not equal:
                if index + 1 >= len(argv) or argv[index + 1].startswith('--'):
                    raise WikiError('CLI_ARGS_MISSING', '%s 缺少参数值。' % key)
                index += 1
                head.append(argv[index])
        else:
            rest.append(token)
        index += 1
    return head + rest


def init_repo(directory):
    repo = Path(directory).expanduser().resolve()
    if repo.exists() and any(repo.iterdir()):
        raise WikiError('TARGET_CONFLICT', '初始化目录必须为空。', '选择一个新的空目录。', public_command(['init', '<new-directory>']))
    policy = json.loads(json.dumps(engine.DEFAULT_POLICY))
    files = {'CORE.md': '# Shared rules\n\n### core.delivery · Delivery\nExplain the result and how it was checked.\n',
             'INDEX.md': '# Topics\n\n- [Example](topics/example.md)\n',
             'topics/example.md': '# Example\n\n### example.help · Tools\nRead the current help before using a new tool.\n',
             'meta/policy.json': json.dumps(policy, ensure_ascii=False, indent=2) + '\n',
             'meta/retired.json': '{"version": 1, "retired": {}}\n',
             '.gitignore': '.local/\n__pycache__/\n*.pyc\n',
             'README.md': '# Rules data\n\nUse `agent-wiki check`, `agent-wiki render --all` and `agent-wiki doctor`.\n'}
    for client in policy['render']['targets']:
        files['adapters/' + client + '.tmpl'] = ('<!-- generated from {{WIKI_ROOT}} @ {{SHA}} -->\n'
                                                  '# Shared rules (' + client + ')\n{{CORE}}\n{{INDEX}}')
    for rel, text in files.items():
        engine.atomic_write(repo / rel, text)
    return {'repo': str(repo), 'message': '已初始化纯数据仓；使用 git init 后可自动提交。',
            'next_command': public_command(['use', str(repo)])}


def doctor(repo, home, policy):
    issues, targets = [], []
    errors = engine.validate(repo, policy)
    issues.extend({'code': 'CHECK_FAILED', 'message': text} for text in errors)
    dirty = bool(engine.run_git(repo, ['status', '--porcelain']).stdout.strip())
    if dirty:
        issues.append({'code': 'WORKTREE_DIRTY', 'message': '数据仓存在未提交修改。'})
    if not errors:
        _, plan = engine.build_plan(repo, home, policy, 'all')
        state = engine.load_state(repo, home)
        for item in plan:
            current = engine.fingerprint(item['path'])
            recorded = state['targets'].get(item['rel'])
            matches = current == item['expected']
            managed = recorded is not None and current == recorded['fingerprint']
            targets.append({'name': item['name'], 'path': str(item['path']), 'matches_source': matches,
                            'managed': managed, 'healthy': matches and managed})
            if not matches or not managed:
                code = 'EXTERNAL_MODIFIED' if recorded and not managed else 'TARGET_CONFLICT' if current and not managed else 'RENDER_NEEDED'
                issues.append({'code': code, 'path': str(item['path']), 'message': '目标与源或管理记录不一致。'})
    result = {'repo': str(repo), 'healthy': not issues, 'dirty': dirty, 'issues': issues, 'targets': targets,
              'healthy_targets': sum(t['healthy'] for t in targets), 'total_targets': len(targets)}
    if issues:
        conflict = any(i['code'] in ('EXTERNAL_MODIFIED', 'TARGET_CONFLICT') for i in issues)
        result['hint'] = ('核对外部修改；确认接管后使用显式 --adopt，接管会备份。' if conflict else
                          '先处理校验或未提交修改，然后同步最新规则。')
        result['next_command'] = public_command(['--repo', str(repo), 'render', '--all', '--home', str(home)] + (['--adopt'] if conflict else []))
        if errors:
            result['next_command'] = public_command(['--repo', str(repo), 'check'])
        elif dirty:
            result['next_command'] = 'git -C ' + public_command([str(repo)]).removeprefix('agent-wiki ') + ' status --short'
    return result, 0 if not issues else 1


def list_rules(repo):
    return [{'anchor': anchor, 'file': item['rel'], 'line': line}
            for item in engine.active_entries(repo)
            for anchor, line in engine.anchors_in(engine.read_text(item['path']))]


def retire_rule(repo, home, policy, args):
    with engine.mutation_lock(repo):
        rows = [row for row in list_rules(repo) if row['anchor'] == args.anchor]
        if not rows:
            raise WikiError('ANCHOR_NOT_FOUND', '未找到锚点：' + args.anchor,
                            '先列出现有锚点。', public_command(['--repo', str(repo), 'rule', 'list']))
        if len(rows) != 1:
            raise WikiError('CHECK_FAILED', '锚点重复，无法退役。')
        row = rows[0]
        text = engine.read_text(engine.output_path(repo, row['file']))
        match = re.search(r'^###\s+' + re.escape(args.anchor) + r'\s*(?:·[^\n]*)?\n.*?(?=^#{1,3}\s|\Z)', text, re.M | re.S)
        retired = engine.load_retired(repo)
        retired[args.anchor] = {'replacement': args.replacement, 'reason': args.reason,
                                'forbidden_phrases': args.forbidden_phrase, 'source': row['file']}
        updates = {row['file']: text[:match.start()] + text[match.end():],
                   'meta/retired.json': json.dumps({'version': 1, 'retired': retired}, ensure_ascii=False, indent=2) + '\n'}
        engine.apply_updates(repo, policy, updates, home, args.message or 'Retire rule: ' + args.anchor,
                             args.no_commit, args.no_render)
    return {'retired': args.anchor, 'replacement': args.replacement}


def dispatch(args, legacy=False):
    engine.LEGACY_MODE = legacy
    cmd, action = args.command, getattr(args, 'action', None)
    if cmd == 'install-bin':
        result = install(args.bin_dir, args.force, args.status)
        return result, 0 if not args.status or result['installed'] else 1
    if cmd == 'init':
        return init_repo(args.directory), 0
    if cmd == 'use':
        if not args.directory:
            return {'repo': read_config().get('repo'), 'config': str(config_file())}, 0
        repo = Path(args.directory).expanduser().resolve()
        if not valid_repo(repo):
            raise WikiError('REPO_NOT_FOUND', '目录缺少必需的数据仓文件。', '先初始化空目录或选择现有数据仓。', public_command(['init', str(repo)]))
        engine.atomic_write(config_file(), json.dumps({'repo': str(repo)}, ensure_ascii=False, indent=2) + '\n')
        return {'repo': str(repo), 'config': str(config_file())}, 0
    try:
        repo = discover(args.repo)
    except WikiError as exc:
        if cmd == 'doctor':
            return {'healthy': False, 'issues': [{'code': exc.code, 'message': exc.message}],
                    'targets': [], 'healthy_targets': 0, 'total_targets': 0,
                    'hint': exc.hint, 'next_command': exc.next_command, 'status': 'partial'}, 1
        raise
    home = Path(args.home or os.environ.get('AGENT_WIKI_HOME') or Path.home()).expanduser().resolve()
    policy = engine.load_policy(repo, args.policy)
    if cmd == 'check':
        errors = engine.validate(repo, policy, staged=args.staged)
        if errors:
            code = 'RETIRED_CONTENT' if any('退役规则回流' in e for e in errors) else 'CHECK_FAILED'
            raise WikiError(code, '检查未通过：\n- ' + '\n- '.join(errors),
                            '修复列出的文件，再运行相同检查。', public_command(['--repo', str(repo), 'check'] + (['--staged'] if args.staged else [])), {'errors': errors})
        return {'repo': str(repo), 'checked': True, 'staged': args.staged, 'message': 'check ok'}, 0
    if cmd == 'doctor':
        return doctor(repo, home, policy)
    if cmd == 'render':
        state = engine.render(repo, home, policy, 'all' if args.all else args.client, args.quiet, args.adopt)
        return {'source_sha': state.get('source_sha'), 'targets': state.get('targets'), 'message': 'render ok'}, 0
    if cmd == 'restore':
        backup = engine.load_state(repo, home).get('last_backup') if args.latest else args.backup
        if not backup or not Path(backup).is_dir():
            raise WikiError('BACKUP_NOT_FOUND', '没有找到可还原的接管备份。', '查看指定 home 的备份目录并提供 --backup。', public_command(['restore', '--help']))
        engine.restore_backup(repo, home, backup)
        return {'restored': str(backup)}, 0
    if cmd == 'rule' and action == 'list':
        return {'rules': list_rules(repo), 'retired': engine.load_retired(repo)}, 0
    if cmd == 'rule' and action == 'retire':
        return retire_rule(repo, home, policy, args), 0
    if cmd == 'upsert' or (cmd == 'rule' and action == 'upsert'):
        body = Path(args.body_file).expanduser().read_text(encoding='utf-8-sig') if args.body_file else args.body
        engine.upsert(repo, policy, args.file, args.anchor, args.title, body, args.message, args.force_revive,
                      home=home, no_commit=args.no_commit or (legacy and not args.message),
                      no_render=args.no_render or (legacy and not args.message))
        return {'file': args.file, 'anchor': args.anchor, 'message': 'upserted ' + args.file + '#' + args.anchor}, 0
    if cmd in ('term', 'term-list', 'term-upsert'):
        skill = policy.get('terms', {}).get('skill')
        if not skill:
            raise WikiError('CONFIG_MISSING', '数据仓未配置词表。', '在 meta/policy.json 配置 terms.skill、defaults 与可选 declarations。', public_command(['--repo', str(repo), 'term', '--help']))
        if cmd == 'term-list' or action == 'list':
            return {'terms': engine.term_entries(engine.output_path(repo, skill).read_text(encoding='utf-8'))}, 0
        rule = Path(args.rule_file).expanduser().read_text(encoding='utf-8-sig') if args.rule_file else args.rule
        engine.term_upsert(repo, policy, args.term, rule, home, args.message, args.no_commit, args.no_render)
        return {'term': args.term, 'message': 'term updated'}, 0
    if cmd == 'dream-preview':
        engine.dream_preview(repo, home, policy, args.days, args.output)
        return {'output': args.output, 'message': 'preview complete'}, 0
    if cmd == 'sync-bundle':
        engine.sync_bundle(repo, Path(args.out).expanduser())
        return {'output': args.out}, 0
    raise WikiError('CLI_INTERNAL_ERROR', '未处理的命令。')


def engine_error(exc, command, args):
    message = str(exc)
    code, hint, next_args = 'CLI_INPUT_ERROR', '查看当前命令帮助并修正输入。', [command.split()[0] if command else 'check', '--help']
    patterns = [
        ('LOCK_TIMEOUT', ('文件锁超时',), '稍后重试；检查是否有其他进程正在同步。'),
        ('GIT_ERROR', ('git add', 'git commit', 'git bundle'), '检查 Git 状态和提交身份；文件已保留。'),
        ('RETIRED_ANCHOR', ('已标记退役',), '查看退役登记；确认需要恢复后使用 --force-revive。'),
        ('RETIRED_CONTENT', ('退役规则回流',), '移除退役内容或按决定更新登记。'),
        ('EXTERNAL_MODIFIED', ('外部改动', '目标发生变化', '接管后目标又有改动'), '先核对 doctor 列出的差异；确认接管后显式 render --all --adopt。'),
        ('TARGET_CONFLICT', ('拒绝接管链接', '拒绝写入', '输出目标重复', '技能目录含链接'), '核对目标路径、目录链接和配置。'),
        ('WORKTREE_DIRTY', ('目标文件已有未提交改动',), '先保存或提交目标文件已有修改。'),
        ('CHECK_FAILED', ('检查失败', '写入被拒绝', '超过', '退役登记读取失败', '状态文件损坏', '词表写入被拒绝'), '修复检查报告列出的项目后重试。'),
        ('CONFIG_MISSING', ('policy.json', 'CONFIG_MISSING'), '检查 meta/policy.json 配置。')]
    for candidate, fragments, explanation in patterns:
        if any(fragment in message for fragment in fragments):
            code, hint = candidate, explanation
            next_args = ['doctor'] if candidate in ('EXTERNAL_MODIFIED', 'TARGET_CONFLICT', 'WORKTREE_DIRTY') else ['check']
            break
    if code == 'CLI_INPUT_ERROR' and command == 'render':
        code = 'RENDER_ERROR'
    if code == 'CLI_INPUT_ERROR' and command == 'restore':
        code = 'RESTORE_ERROR'
    repo, home = (getattr(args, 'repo', None), getattr(args, 'home', None)) if args else (None, None)
    if repo:
        next_args = ['--repo', repo, *next_args]
    if home and next_args[-1] != '--help':
        next_args += ['--home', home]
    return WikiError(code, message, hint, public_command(next_args))


def main(argv=None, *, legacy=False):
    configure_streams()
    raw = list(sys.argv[1:] if argv is None else argv)
    json_mode = '--json' in raw or ('--text' not in raw and not legacy and not sys.stdout.isatty())
    parser, command, args, capture = build_parser(), None, None, io.StringIO()
    _, layers, _ = parser_context(parser, raw)
    command = ' '.join(layers) or None
    try:
        if '--json' in raw and '--text' in raw:
            raise WikiError('CLI_PARSE_ERROR', '--json 与 --text 不能同时使用。')
        parsed_output = io.StringIO()
        try:
            with contextlib.redirect_stdout(parsed_output):
                args = parser.parse_args(extract_global(raw))
        except SystemExit as exc:
            if exc.code == 0:
                if json_mode:
                    emit('help', {'help': parsed_output.getvalue()}, True)
                else:
                    print(parsed_output.getvalue(), end='')
                return 0
            raise
        command = args.command + (' ' + args.action if getattr(args, 'action', None) else '')
        with contextlib.redirect_stdout(capture):
            payload, exit_code = dispatch(args, legacy)
        logs = capture.getvalue().strip()
        if logs:
            payload['log'] = logs
        if legacy and not json_mode:
            if logs:
                print(logs)
            elif not getattr(args, 'quiet', False):
                print(payload.get('message', 'ok'))
        else:
            emit(command, payload, json_mode)
        return exit_code
    except SystemExit as exc:
        if isinstance(exc.code, int):
            return exc.code
        error = engine_error(exc.code, command or '', args)
    except WikiError as exc:
        error = exc
    except FileNotFoundError as exc:
        error = WikiError('FILE_NOT_FOUND', '文件不存在：%s' % exc.filename,
                          '检查输入文件路径。', public_command(['--repo', args.repo, 'check']) if args and args.repo else public_command(['use']))
    except (ValueError, UnicodeError) as exc:
        error = WikiError('CLI_INPUT_ERROR', str(exc), '检查输入编码、格式与配置。', public_command(['check']))
    except OSError as exc:
        code = 'INSTALL_ERROR' if command == 'install-bin' else 'RESTORE_ERROR' if command == 'restore' else 'RENDER_ERROR' if command == 'render' else 'CLI_INTERNAL_ERROR'
        error = WikiError(code, str(exc), '检查路径权限和磁盘状态。', public_command(['doctor']))
    except Exception as exc:
        error = WikiError('CLI_INTERNAL_ERROR', str(exc), '检查 doctor 输出及当前配置。', public_command(['doctor']))
    if '--json' in raw and '--text' in raw:
        corrected = [token for token in raw if token != '--text']
        error.hint = '选择一种输出格式；以下命令保留 JSON。'
        error.next_command = public_command(corrected)
    elif error.code in ('CLI_PARSE_ERROR', 'CLI_ARGS_MISSING'):
        error.hint, error.next_command, error.details = parse_hint(parser, raw, error.message)
    if not error.hint:
        error.hint, error.next_command = '查看命令帮助后重试。', public_command(['--help'])
    if capture.getvalue().strip():
        error.details['completed_steps'] = capture.getvalue().strip()
    if '--json' in raw:
        if '--json' not in error.next_command:
            error.next_command += ' --json'
    elif '--text' in raw and '--text' not in error.next_command:
        error.next_command += ' --text'
    payload = {'healthy': False, 'issues': [{'code': error.code, 'message': error.message}]} if command == 'doctor' else {}
    emit(command, payload, json_mode, error)
    return error.exit_code
