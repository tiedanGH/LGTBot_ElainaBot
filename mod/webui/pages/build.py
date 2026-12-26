#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「引擎编译」标签 —— 在 WebUI 内调度 bash build.sh,日志实时回显。

★ 安全准则 ★
  · **没有任何自动编译 / 自动清理 / 后台调度**。``bash build.sh`` /
    ``--clean`` / ``rm -rf build/`` 这些破坏性动作全部通过 ``render_*``
    端点暴露，而端点**必须用户在仪表盘点按钮 + confirm 触发**;
    后端不在任何 @on_load、定时器或框架钩子里主动调用。
  · ``_start_build`` / ``_kill_build`` / ``render_build_remove`` 在动手
    之前都 ``log.info`` 一条 audit 日志，记录命令 + 路径。
  · 上报「文件自动消失」时，先到主框架 plugin 日志找 ``[build-*]`` /
    ``[cache-clear]`` 这些 audit 行:没有 = 不是本插件做的(可能是
    LGTBot C++ 引擎自身、外部脚本、或 git pull 触发的文件变化)。

进程模型:
  · 子进程用 ``subprocess.Popen(..., start_new_session=True)`` 独立 session,
    父进程(整个 ElainaBot 框架)退出 / 热重载都不会牵连编译进程。重新打开
    Web UI 时，从 ``data/build/state.json`` 取 PID,``_is_alive`` 检查是否
    还活着 —— 仍跑就接着展示日志，跑完就显示空闲。存活探测先
    ``waitpid(WNOHANG)`` 收尸再退回 ``kill(0)``:Popen 对象没人保留,已退出
    的子进程是僵尸,单靠 kill(0) 会一直误判"仍在编译"(见 ``_is_alive``)。
  · stdout / stderr 重定向到 ``data/build/build.log``;若系统装了 util-linux
    ``script`` 命令，用 ``script -qfec '<cmd>' /dev/null`` 包一层伪 tty,
    让 cmake / gcc / clang 输出彩色 ANSI escape 序列(直接重定向 stdout 时
    多数工具默认关闭颜色)。fallback 到无伪 tty(日志仍可读，只是没颜色)。
  · 自身的 ``_ansi_to_segments`` 把日志里的 ``\\x1b[...m`` escape 解析成结构化段
   ``[{t,b,c}]``(文本 / 粗体 / 前景色,支持 30-37 / 90-97),
    JSON 交给前端直接建 DOM 节点 —— 日志内容全程不以 HTML 字符串形态传输;其他 control char 全剥掉。
  · 终止编译:``os.killpg(os.getpgid(pid), SIGTERM)`` —— 整个 session 一起死，
    包括 build.sh fork 的 cmake / make / g++。2 秒不响应升级 SIGKILL。

命令注入防护(关键!):
  · 全部 subprocess.Popen 调用用 **list 形式**,不传 shell=True。
  · 「编译指定目标」的 target 名称走两道闸:
    1. 前端 confirm 前 regex 校验 ``^[A-Za-z_][A-Za-z0-9_\\-]{0,62}$``
    2. 后端 ``_validate_target_name`` 再校验同样规则;前端绕过(改 JS)也无法
       让特殊字符进入 argv
  · target 名经 ``target_handler``(``POST /api/ext/lgtbot/build/target``)校验后写到
    ``data/build/build_target_input.json`` 临时文件，后端读 JSON 取出来再过
    校验。``json.loads`` 本身就杜绝任何 shell 转义可能(里面是字符串字面量，
    不是 shell 字符串)。
  · 交给 shell(``script`` / ``bash -c``)的命令串是**常量 wrapper**(见
    ``_BUILD_WRAPPER``);真正要跑的 argv 经环境变量 ``LGTBOT_ARGV_NL`` 作为
    数据传入，wrapper 用 ``mapfile`` 读回 bash 数组按元素执行 —— shell 从不对
    argv 元素分词，target 名无论如何都到不了命令行 tokenize 阶段。

状态文件:
  · ``data/build/state.json``  {pid, start_time, cmd_display, cmd_argv, target,
                                started_iso, finished, running, audit_id}
  · ``data/build/build.log``   编译输出(每次启动覆盖)
  · ``data/build/build_target_input.json``  自定义 target 参数(JS POST 写入)

状态文件放 ``data/build/`` 子目录而非 ``data/engine/``,与引擎自身数据分离;
framework 配置入口非递归扫 data/,子目录天然不可见，不会污染配置列表。
"""

from __future__ import annotations

import html as _html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime

from core.base.logger import get_logger, PLUGIN
from ... import boot
from ...ops import audit

log = get_logger(PLUGIN, 'LGTBot')

_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')


def _load(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), 'r', encoding='utf-8') as f:
        return f.read()


TAB_HTML = _load('build/build.html')
TAB_CSS = _load('build/build.css')
TAB_JS = _load('build/build.js')


# ─────────────────────────────────────────────────────────────────────────
# 路径常量 —— data/build/ 子目录集中所有编译相关运行时数据
# ─────────────────────────────────────────────────────────────────────────
BUILD_DATA_DIR = os.path.join(boot.DATA_DIR, 'build')
STATE_PATH     = os.path.join(BUILD_DATA_DIR, 'state.json')
LOG_PATH       = os.path.join(BUILD_DATA_DIR, 'build.log')
PARAMS_PATH    = os.path.join(BUILD_DATA_DIR, 'build_target_input.json')
# wrapper 跑完把退出码写到这里;get_build_state() 探测到 PID 已死时读它,落进 state.json 的 returncode
STATUS_PATH    = os.path.join(BUILD_DATA_DIR, 'last_exit_status')

os.makedirs(BUILD_DATA_DIR, exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────
# 目标名白名单 —— 如 ``markdown2image`` / ``LGTBot_ElainaBot`` / ``numcomb``;
# 限制最大 63 字符,严禁任何 shell metachar(空格 ; | & $ \\ ` ( ) < > " ' 等)。
# ─────────────────────────────────────────────────────────────────────────
_TARGET_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_\-]{0,62}$')


def _validate_target_name(name: str) -> bool:
    """目标名严格白名单。后端最后一道闸，前端绕过也卡得住。"""
    return bool(name) and bool(_TARGET_RE.match(name))


# ─────────────────────────────────────────────────────────────────────────
# 状态文件读写
# ─────────────────────────────────────────────────────────────────────────

def _read_state() -> dict:
    """读 state.json;不存在 / 损坏返回 ``{}``。"""
    try:
        with open(STATE_PATH, 'r', encoding='utf-8') as f:
            return json.load(f) or {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning(f'读 build state 失败：{e}')
        return {}


def _write_state(d: dict) -> None:
    try:
        with open(STATE_PATH, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f'写 build state 失败：{e}')


# Windows 无 WNOHANG(也无 waitpid 任意 pid 语义)→ None 时跳过收尸直接 kill 探测
_WNOHANG = getattr(os, 'WNOHANG', None)


def _is_alive(pid) -> bool:
    """进程存活探测,**附带收尸**;0/None/非法 直接 False。

    不能只用 ``os.kill(pid, 0)``:``_start_build`` 不保留 Popen 对象(为了跨热重载 / 重启从 state.json 恢复),
    没人 wait 的已退出子进程是**僵尸**,对 kill(0) 依然"存活",running 永远不翻转。

    所以先 ``waitpid(pid, WNOHANG)``:是本进程子进程且已退出 → 当场收尸判死;
    ``(0, 0)`` → 真在跑。``ChildProcessError``(execv / 进程重启后 state.json
    里的旧 PID 已不是我们的孩子)与 Windows 回退 kill(0) 探测。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:            # waitpid 的 0/-N 是「任意子进程/进程组」语义,必须挡掉
        return False
    if _WNOHANG is not None:
        try:
            wpid, _status = os.waitpid(pid, _WNOHANG)
            return wpid == 0
        except ChildProcessError:
            pass            # 不是我们的子进程 → 走 kill(0) 探测
        except (OverflowError, OSError):
            pass
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError, ValueError):
        return False
    except PermissionError:
        # 进程存在但属于别的 uid。理论上不会(我们启动的);保守视为存活。
        return True
    except OSError:
        return False


def _log_size() -> int:
    try:
        return os.path.getsize(LOG_PATH) if os.path.isfile(LOG_PATH) else 0
    except OSError:
        return 0


def _read_exit_status() -> int | None:
    """读 STATUS_PATH 文件取 shell wrapper 写入的退出码;缺失 / 损坏返回 None。"""
    try:
        with open(STATUS_PATH, 'r', encoding='utf-8') as f:
            txt = f.read().strip()
        if txt.lstrip('-').isdigit():
            return int(txt)
    except (FileNotFoundError, OSError, ValueError):
        pass
    return None


def _compute_elapsed(state: dict) -> int | None:
    """从 ``start_time`` 和 ``finished_time`` 计算秒级 elapsed;
    任一缺失返回 None(meta 瞬时任务不展示用时)。
    """
    st = state.get('start_time')
    ft = state.get('finished_time')
    if not isinstance(st, (int, float)) or not isinstance(ft, (int, float)):
        return None
    return max(0, int(ft - st))


def _fmt_duration(sec: int) -> str:
    """同面板 buildFmtDuration:「N 秒」/「N 分 M 秒」/「H 时 M 分」。"""
    if sec < 60:
        return f'{sec} 秒'
    if sec < 3600:
        return f'{sec // 60} 分 {sec % 60} 秒'
    return f'{sec // 3600} 时 {sec % 3600 // 60} 分'


def _audit_detail(state: dict, result: str, *extra: str) -> str:
    """审计详情:目标名(编译指定目标时) + 结果 + 括号里的 PID、额外项与编译用时;列出目标这类非编译任务不带用时。"""
    parts = [f'PID {state.get("pid")}', *extra]
    elapsed = state.get('elapsed_sec')
    if state.get('kind') != 'meta' and isinstance(elapsed, int):
        parts.append(f'用时 {_fmt_duration(elapsed)}')
    target = state.get('target')
    return (f'{target}：' if target else '') + f'{result} ({"，".join(parts)})'


def _audit_result(state: dict, rc) -> tuple:
    """任务结束时审计条目的 ``(是否成功, 详情)``;没有退出码 = 被信号打断。"""
    meta = state.get('kind') == 'meta'
    if rc == 0:
        return True, _audit_detail(state, '已完成' if meta else '编译成功')
    if rc is None:
        return False, _audit_detail(state, '已中断')
    return False, _audit_detail(state, '失败' if meta else '编译失败', f'退出码 {rc}')


def get_build_state() -> dict:
    """对外:返回完整状态 dict。

    若 state 标记 running 但 PID 已死，补全 finished + returncode(读
    STATUS_PATH 取 wrapper 写入的退出码，可能 None —— 被 SIGKILL 等情况)
    + finished_time + elapsed_sec(用于 UI「上次任务  用时 X 分 Y 秒」)。

    ``kind`` 字段决定 UI badge 文案:
      · ``'build'`` —— 编译类(完整 / 增量 / 桥接层 / 自定义 / 清理重编),
                       结束后按 returncode 显示 ✅ 编译成功 / ❌ 编译失败
      · ``'meta'``  —— 非编译类(列出目标 / 删 build/),仅显示「已完成」
    """
    state = _read_state()
    pid = state.get('pid')
    running = _is_alive(pid) if pid else False
    if state and not running and not state.get('finished'):
        rc = _read_exit_status()
        state['finished'] = True
        state['running'] = False
        if rc is not None:
            state['returncode'] = rc
        # 完成时间 + 耗时 —— 在 finalize 这一刻记录,跨重启读 state 仍能展示
        state['finished_time'] = time.time()
        elapsed = _compute_elapsed(state)
        if elapsed is not None:
            state['elapsed_sec'] = elapsed
        _write_state(state)
        audit.finish(state.get('audit_id', ''), *_audit_result(state, rc))
    # 已运行秒数在服务端算好:started_iso 是不带时区的服务器本地时间,浏览器的时区 / 时钟与服务器不一致时据它算出的用时不可信
    start = state.get('start_time')
    running_sec = max(0, int(time.time() - start)) if running and isinstance(start, (int, float)) else None
    return {
        'running': running,
        'pid': pid if running else None,
        'cmd_display': state.get('cmd_display', ''),
        'cmd_argv': state.get('cmd_argv', []),
        'kind': state.get('kind', 'build'),
        'started_iso': state.get('started_iso', ''),
        'running_sec': running_sec,
        'finished': state.get('finished', False),
        'returncode': state.get('returncode'),
        'elapsed_sec': state.get('elapsed_sec'),
        'log_size': _log_size(),
    }


# ─────────────────────────────────────────────────────────────────────────
# 启动 / 终止 编译
# ─────────────────────────────────────────────────────────────────────────

# 固定 wrapper 脚本(模块常量,不含任何用户/动态数据)——
# 真正要跑的构建命令通过环境变量 LGTBOT_ARGV_NL(换行分隔)传入,``mapfile`` 读回 bash 数组后 ``"${_cmd[@]}"`` 逐元素执行:
# shell **不对数组元素再做分词 / 通配 / 展开**,用户可控的 target 永远到不了命令行 tokenize 阶段。
# argv 元素均无换行(全是硬编码常量 + 白名单 target),换行分隔安全。退出码写 LGTBOT_STATUS_FILE,并向 LGTBOT_LOG_FILE 追加 ``[exit:N]``。
_BUILD_WRAPPER = (
    'mapfile -t _cmd <<< "$LGTBOT_ARGV_NL"; '
    '"${_cmd[@]}"; status=$?; '
    'printf "%s" "$status" > "$LGTBOT_STATUS_FILE"; '
    'printf "\\n[exit:%s]\\n" "$status" >> "$LGTBOT_LOG_FILE"; '
    'exit "$status"'
)


def _wrap_for_subprocess() -> list:
    """最终给 Popen 的 argv(list 形式，绝不 shell=True)。

    返回值只含**字面量**:要跑的构建命令由 ``_start_build`` 经 env 传入,不拼
    进这里的命令行。优先 util-linux ``script`` 提供伪 tty 让 cmake / gcc 保留
    彩色 ANSI;缺失回退纯 bash(无色但仍工作)。两条路径都在 bash 下执行
    ``_BUILD_WRAPPER``,末尾把退出码写 STATUS_PATH 供 get_build_state() 读取。
    """
    script_bin = shutil.which('script')
    if script_bin:
        # script -c 的命令串同样是常量:让它在 bash 下跑 env 里的 wrapper。
        return [script_bin, '-qfec', 'bash -c "$LGTBOT_WRAP"', '/dev/null']
    return ['bash', '-c', _BUILD_WRAPPER]


# 删除 build/ 在工作线程里跑(webui.main._threaded),删的期间不许再起编译、也不许再删一次;锁挂在持久 dict,跨热重载仍认得
BUILD_DIR_LOCK_KEY = 'build_dir_lock'


def _build_dir_lock() -> threading.Lock:
    return boot._get_persistent().setdefault(BUILD_DIR_LOCK_KEY, threading.Lock())


def _start_build(argv: list, action: str, kind: str = 'build',
                 src: str = audit.SRC_PANEL, target: str = '') -> dict:
    """启动一个编译子进程。

    Args:
      argv:要执行的构建命令 list,例如 ``['bash', 'build.sh', '-i']``。经
           env(``LGTBOT_ARGV_NL``)作为数据传给常量 wrapper 执行(见
           ``_BUILD_WRAPPER``),不拼进命令行 —— 无注入风险。
      action:任务名，例如 ``'增量编译桥接层'``，也是审计里的动作。
      kind:``'build'`` 编译类(显示成功/失败)或 ``'meta'`` 非编译类
           (列目标 / 删 build/,只显示「已完成」)。
      src:审计「来源」——面板按钮默认 SRC_PANEL,编译 API 传 SRC_API。
      target:编译指定目标时的目标名，UI 上接在任务名后面;审计里写进详情,不占动作列的宽度。

    成功返回 ``{success: True, message, pid}``,失败 ``{success: False, message}``。
    """
    if _build_dir_lock().locked():
        return {'success': False, 'message': '正在删除 build/ 目录，请等它结束后再启动'}
    display = f'{action} {target}' if target else action
    state = get_build_state()
    if state['running']:
        return {
            'success': False,
            'message': f'已有编译在进行中 ({state["cmd_display"]}， PID {state["pid"]})，'
                       f'请先「终止编译」再启动新任务',
        }

    # 清掉上次的退出码文件 —— 必须先清,不然 get_build_state 探测到 PID 已死
    # 时会立刻把旧的 returncode 读进新 state(看起来像新任务一启动就失败)
    try:
        if os.path.isfile(STATUS_PATH):
            os.remove(STATUS_PATH)
    except OSError:
        pass

    # 清空旧日志,写入命令头
    try:
        with open(LOG_PATH, 'w', encoding='utf-8') as f:
            f.write(f'[{datetime.now().isoformat(timespec="seconds")}] '
                    f'$ {" ".join(shlex.quote(a) for a in argv)}\n')
    except Exception as e:
        return {'success': False, 'message': f'无法创建日志文件：{e}'}

    actual_cmd = _wrap_for_subprocess()
    log_f = open(LOG_PATH, 'ab', buffering=0)

    # 强制彩色输出环境变量(对支持的工具生效)
    env = os.environ.copy()
    env.update({
        'CMAKE_COLOR_DIAGNOSTICS': 'ON',
        'CLICOLOR_FORCE': '1',
        'FORCE_COLOR': '1',
        'TERM': 'xterm-256color',
    })
    # 要执行的构建命令 + 退出码/日志文件路径,全部经 env 作为**数据**传给常量 wrapper(见 _BUILD_WRAPPER),不进入任何命令行 tokenize。
    env.update({
        'LGTBOT_ARGV_NL': '\n'.join(argv),
        'LGTBOT_STATUS_FILE': STATUS_PATH,
        'LGTBOT_LOG_FILE': LOG_PATH,
        'LGTBOT_WRAP': _BUILD_WRAPPER,
    })

    try:
        proc = subprocess.Popen(
            actual_cmd,
            cwd=boot.PLUGIN_DIR,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,   # 独立 session/process group,父进程死了不被牵连
            env=env,
            close_fds=True,
        )
    except FileNotFoundError as e:
        log_f.close()
        return {'success': False, 'message': f'命令未找到：{e}'}
    except Exception as e:
        log_f.close()
        return {'success': False, 'message': f'启动失败：{e}'}
    finally:
        log_f.close()  # 子进程已 dup fd,父进程不需要持有

    state = {
        'pid': proc.pid,
        'start_time': time.time(),
        'cmd_display': display,
        'cmd_argv': argv,   # 显示用,不含 script 包装(用户看了易懂)
        'target': target,
        'kind': kind,
        'started_iso': datetime.now().isoformat(timespec='seconds'),
        'finished': False,
        'running': True,
        'returncode': None,
    }
    # 审计先记「等待中」;结束时 get_build_state 收尾(或 _kill_build 终止)按 audit_id 改写成结果
    state['audit_id'] = audit.record('build', action, _audit_detail(state, '已启动'), src=src, pending=True)
    _write_state(state)

    log.info(f'[build] 已启动：{display} (PID {proc.pid}， kind={kind})')
    return {'success': True, 'message': f'已启动：{display}', 'pid': proc.pid}


def _kill_build(src: str = audit.SRC_PANEL) -> dict:
    """对当前 build 进程发 SIGTERM(2s 不响应升级 SIGKILL)。"""
    state = get_build_state()
    if not state['running']:
        return {'success': False, 'message': '当前没有编译在进行'}
    pid = state['pid']
    try:
        pgid = os.getpgid(int(pid))
    except (ProcessLookupError, PermissionError, OSError) as e:
        audit.record('build', '终止编译', f'获取进程组失败: {e}', ok=False, src=src)
        return {'success': False, 'message': f'获取进程组失败：{e}'}

    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError) as e:
        audit.record('build', '终止编译', f'SIGTERM 失败: {e}', ok=False, src=src)
        return {'success': False, 'message': f'SIGTERM 失败：{e}'}

    # 最多等 2s 让进程优雅退出;否则 SIGKILL
    for _ in range(20):
        time.sleep(0.1)
        if not _is_alive(pid):
            break
    else:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            pass

    # 写 finished + 完成时间 + 耗时(用户手动终止也算「用时 N 秒」展示)
    s = _read_state()
    s['finished'] = True
    s['running'] = False
    s['finished_time'] = time.time()
    elapsed = _compute_elapsed(s)
    if elapsed is not None:
        s['elapsed_sec'] = elapsed
    _write_state(s)
    audit.finish(s.get('audit_id', ''), False, _audit_detail(s, '已终止'))

    # 在日志末尾追加一条提示,方便用户对应得上
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'\n[{datetime.now().isoformat(timespec="seconds")}] '
                    f'⛔ 用户主动终止 (PID {pid})\n')
    except Exception:
        pass

    audit.record('build', '终止编译', f'PID {pid}', src=src)
    return {'success': True, 'message': f'已终止编译进程 (PID {pid})'}


# ─────────────────────────────────────────────────────────────────────────
# 日志读取 + ANSI 解析成结构化段
# ─────────────────────────────────────────────────────────────────────────

# CSI 序列 \x1b[<params>m;我们只关心 m 结尾的 SGR(颜色 / 粗体)
_SGR_RE = re.compile(r'\x1b\[([0-9;]*)m')
# 其它 escape(光标移动 / 清屏等)整段剥掉,UI 不需要
_OTHER_CSI_RE = re.compile(r'\x1b\[[0-9;?]*[ABCDEFGHJKLSTfilmnpsu]')
_OTHER_ESC_RE = re.compile(r'\x1b[=>()]?[0-9A-Za-z]')
# 删 NULL / BEL / 表单进给等
_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')

# SGR 颜色码 → CSS color(只覆盖 30-37 / 90-97 前景色)
_SGR_FG = {
    30: '#3b3b3b', 31: '#d33', 32: '#3a3', 33: '#c80',
    34: '#36c', 35: '#a3a', 36: '#1aa', 37: '#aaa',
    90: '#888', 91: '#f88', 92: '#8d8', 93: '#dd6',
    94: '#88f', 95: '#f8f', 96: '#6dd', 97: '#eee',
}


def _ansi_to_segments(text: str) -> list:
    """ANSI escape → 结构化段列表(只支持 SGR 前景色 + 粗体;其他 escape 剥掉)。

    返回 ``[{'t': 文本, 'b': 1(粗体,可选), 'c': '#rgb'(前景色,可选)}, ...]``,
    经 JSON 原样交给前端,由 JS 用 createTextNode / CSSOM 直接建 DOM 节点。
    日志内容从头到尾不出现 HTML 字符串,前端也就没有任何 HTML 解析环节。
    """
    if not text:
        return []
    # 先把 \r 转 \n(script 命令可能产生 CR/LF 混乱)
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    segments: list = []
    bold = False
    color = ''

    def emit(chunk: str) -> None:
        # 清掉其它 CSI / 控制字符;空块不产生段
        chunk = _OTHER_CSI_RE.sub('', chunk)
        chunk = _OTHER_ESC_RE.sub('', chunk)
        chunk = _CTRL_RE.sub('', chunk)
        if not chunk:
            return
        seg: dict = {'t': chunk}
        if bold:
            seg['b'] = 1
        if color:
            seg['c'] = color
        segments.append(seg)

    pos = 0
    for m in _SGR_RE.finditer(text):
        emit(text[pos:m.start()])
        # SGR 状态机:0 复位 / 1 粗体 / 30-37+90-97 前景色。新前景色替换旧值
        # (而非嵌套),与 ANSI 语义一致。
        for code_str in (m.group(1) or '0').split(';'):
            try:
                code = int(code_str)
            except ValueError:
                continue
            if code == 0:
                bold = False
                color = ''
            elif code == 1:
                bold = True
            elif code in _SGR_FG:
                color = _SGR_FG[code]
        pos = m.end()

    emit(text[pos:])
    return segments


def _read_log_tail(max_bytes: int = 64 * 1024) -> str:
    """读日志末尾 ``max_bytes`` 字节(decode utf-8,容错)。"""
    if not os.path.isfile(LOG_PATH):
        return ''
    try:
        size = os.path.getsize(LOG_PATH)
        offset = max(0, size - max_bytes)
        with open(LOG_PATH, 'rb') as f:
            f.seek(offset)
            data = f.read()
        return data.decode('utf-8', errors='replace')
    except Exception as e:
        return f'[读取日志失败：{e}]\n'


# ─────────────────────────────────────────────────────────────────────────
# 数据入口 + action 端点
# ─────────────────────────────────────────────────────────────────────────

def _read_last_custom_target() -> str:
    """读 PARAMS_PATH 取上一次「编译指定目标」的 target,经过白名单校验后返回;
    任一环节失败返回空串(等价于"无历史值"——前端 prompt 不预填)。

    这是 prompt 预填功能的数据源 —— 用户连续编译同一个 target 时不用重复
    输入。文件由 buildCustom 经 ``target_handler`` 写入。
    """
    try:
        with open(PARAMS_PATH, 'r', encoding='utf-8') as f:
            params = json.load(f) or {}
        candidate = (params.get('target') or '').strip()
        if _validate_target_name(candidate):
            return candidate
    except Exception:
        pass
    return ''


def get_data() -> str:
    """页面渲染时填入 ``<script id="build-data">``。"""
    state = get_build_state()
    log_text = _read_log_tail(64 * 1024)
    payload = {
        'state': state,
        'log_segments': _ansi_to_segments(log_text),
        'log_size': _log_size(),
        'last_custom_target': _read_last_custom_target(),
        'plugin_dir': boot.PLUGIN_DIR,
        'build_sh_exists': os.path.isfile(os.path.join(boot.PLUGIN_DIR, 'build.sh')),
        'build_dir_exists': os.path.isdir(os.path.join(boot.PLUGIN_DIR, 'build')),
        'has_script_cmd': bool(shutil.which('script')),
    }
    data_json = json.dumps(payload, ensure_ascii=False, default=str)
    return data_json.replace('</script>', '<\\/script>')


def _fragment(payload: dict) -> str:
    body = json.dumps(payload, ensure_ascii=False, default=str)
    return f'<pre id="result">{_html.escape(body)}</pre>'


def _require_build_dir() -> tuple[bool, str]:
    """增量编译前置:build/ 必须已存在"""
    if not os.path.isdir(os.path.join(boot.PLUGIN_DIR, 'build')):
        return False, '增量编译要求 build/ 目录已存在，请先「完整编译」'
    return True, ''


def _require_build_sh() -> tuple[bool, str]:
    if not os.path.isfile(os.path.join(boot.PLUGIN_DIR, 'build.sh')):
        return False, 'build.sh 不存在，无法启动编译'
    return True, ''


def render_build_full() -> str:
    """🚀 完整编译 —— bash build.sh"""
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    return _fragment(_start_build(['bash', 'build.sh'], '完整编译'))


def render_build_incr() -> str:
    """⚡ 增量编译 —— bash build.sh -i"""
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    ok, msg = _require_build_dir()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    return _fragment(_start_build(['bash', 'build.sh', '-i'], '增量编译'))


def render_build_bridge() -> str:
    """🔌 增量编译桥接层 —— bash build.sh -i -t LGTBot_ElainaBot"""
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    ok, msg = _require_build_dir()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    return _fragment(_start_build(
        ['bash', 'build.sh', '-i', '-t', 'LGTBot_ElainaBot'],
        '增量编译桥接层'))


def render_build_list() -> str:
    """📋 列出可编译目标 —— bash build.sh --list-targets

    kind='meta':非编译任务，UI 只显示「已完成」灰色 badge,不展示
    成功/失败(因为「列出」无所谓成功失败，只看日志输出即可)。
    """
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    return _fragment(_start_build(
        ['bash', 'build.sh', '--list-targets'], '列出可编译目标', kind='meta'))


def render_build_custom() -> str:
    """🎯 编译指定目标 —— 从 PARAMS_PATH 读 target,严格白名单后启动。

    PARAMS_PATH 由 ``target_handler`` 写入，
    内容形如 ``{"target": "numcomb"}``。后端读 JSON 后再次校验，**不信任前端**。
    """
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    ok, msg = _require_build_dir()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    try:
        with open(PARAMS_PATH, 'r', encoding='utf-8') as f:
            params = json.load(f)
    except FileNotFoundError:
        return _fragment({'success': False, 'message': '目标参数文件不存在，请重新点击「编译指定目标」'})
    except Exception as e:
        return _fragment({'success': False, 'message': f'读取目标参数失败：{e}'})
    target = (params.get('target') or '').strip()
    if not _validate_target_name(target):
        return _fragment({
            'success': False,
            'message': f'目标名称非法：{target!r} (只允许字母数字下划线连字符，'
                       f'长度 1-63，必须以字母或下划线开头)',
        })
    return _fragment(_start_build(
        ['bash', 'build.sh', '-i', '-t', target],
        '增量编译目标', target=target))


def render_build_new_target() -> str:
    """✨ 编译新游戏目标 —— bash build.sh -t <target>(不带 -i)。

    与「编译指定目标」的差异:**重跑 CMake 配置**再构建。新增的游戏目录不在
    build/ 的 CMake 缓存里,增量模式(-i 跳过配置)会报 "No rule to make
    target";必须走 configure 让 CMake 发现新 target。参数文件与目标校验
    完全复用 custom 的通道(同一个 PARAMS_PATH,JS 侧共用输入流程)。
    """
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    # configure 会自建 build/,但只含单个 target 的构建树跑不起引擎 ——
    # 从未完整编译过的环境应先走「完整编译」,与 API 端 409 语义一致
    if not os.path.isdir(os.path.join(boot.PLUGIN_DIR, 'build')):
        return _fragment({'success': False,
                          'message': 'build/ 目录不存在，请先「完整编译」再单独编译新游戏'})
    try:
        with open(PARAMS_PATH, 'r', encoding='utf-8') as f:
            params = json.load(f)
    except FileNotFoundError:
        return _fragment({'success': False, 'message': '目标参数文件不存在，请重新点击「编译新游戏目标」'})
    except Exception as e:
        return _fragment({'success': False, 'message': f'读取目标参数失败：{e}'})
    target = (params.get('target') or '').strip()
    if not _validate_target_name(target):
        return _fragment({
            'success': False,
            'message': f'目标名称非法：{target!r} (只允许字母数字下划线连字符，'
                       f'长度 1-63，必须以字母或下划线开头)',
        })
    return _fragment(_start_build(
        ['bash', 'build.sh', '-t', target],
        '编译新游戏目标', target=target))


async def target_handler(request) -> 'web.Response':
    """``POST /api/ext/lgtbot/build/target`` body ``{"target"}`` —— 「编译指定目标 / 新游戏目标」先把目标写进 PARAMS_PATH,再触发对应动作;目标名不合法时 400。"""
    from aiohttp import web
    try:
        body = await request.json()
    except Exception:
        body = None
    target = body.get('target') if isinstance(body, dict) else None
    target = target.strip() if isinstance(target, str) else ''
    if not _validate_target_name(target):
        return web.json_response({'success': False, 'message': '目标名称非法：只允许字母、数字、下划线和连字符，长度 1-63，首字符为字母或下划线'}, status=400)
    try:
        tmp = PARAMS_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'target': target}, f)
        os.replace(tmp, PARAMS_PATH)
    except OSError as e:
        return web.json_response({'success': False, 'message': f'写入参数文件失败：{e}'}, status=500)
    return web.json_response({'success': True})


def render_build_kill() -> str:
    """🛑 终止当前编译进程"""
    return _fragment(_kill_build())


def render_build_clean() -> str:
    """🧹 清理重编 —— bash build.sh --clean(删 build/ 后重新完整编译)"""
    ok, msg = _require_build_sh()
    if not ok:
        return _fragment({'success': False, 'message': msg})
    return _fragment(_start_build(
        ['bash', 'build.sh', '--clean'],
        '清理重编 (--clean)'))


def _write_meta_done(display: str, argv: list, returncode: int) -> None:
    """记录一次「同步完成」的 meta 任务到 state.json,让 UI 显示「已完成」灰 badge。

    用于 render_build_remove 这种不启动子进程、瞬时完成的动作。
    """
    now = datetime.now().isoformat(timespec='seconds')
    _write_state({
        'pid': None,
        'start_time': time.time(),
        'cmd_display': display,
        'cmd_argv': argv,
        'kind': 'meta',
        'started_iso': now,
        'finished': True,
        'running': False,
        'returncode': returncode,
    })


def render_build_remove() -> str:
    """🗑 删除 build/ 目录 —— 工作线程里 ``shutil.rmtree``,期间持 build 目录锁,不启动子进程。

    Python 直接调用 rmtree(不走 subprocess),避免任何 shell 介入。
    完成后写 state.json(``kind='meta'``)让 UI 标记「已完成」。

    Audit:本函数只能由用户在仪表盘点「🗑 删除 build/ 目录」按钮 + 双次
    confirm 后触发(见 build.js::buildRemove);后端不主动调用。
    rmtree 前后各 ``log.info`` 一条 audit 日志便于事后排查。
    """
    lock = _build_dir_lock()
    if not lock.acquire(blocking=False):
        return _fragment({'success': False, 'message': '正在删除 build/ 目录，请勿重复操作'})
    try:
        return _remove_build_dir()
    finally:
        lock.release()


def _remove_build_dir() -> str:
    state = get_build_state()
    if state['running']:
        return _fragment({
            'success': False,
            'message': '编译进行中，无法删除 build/(请先「终止编译」)',
        })
    build_dir = os.path.join(boot.PLUGIN_DIR, 'build')
    display_argv = ['rm', '-rf', 'build']  # 仅展示用,实际是 Python rmtree
    if not os.path.isdir(build_dir):
        log.info(f'[build-remove] 跳过(目录不存在):{build_dir}')
        _write_meta_done('删除 build/ 目录 (目录原本不存在)', display_argv, 0)
        return _fragment({'success': True, 'message': 'build/ 目录不存在，无需删除', 'removed': False})
    log.info(f'[build-remove] 开始删除:{build_dir}')
    try:
        shutil.rmtree(build_dir)
    except Exception as e:
        log.warning(f'[build-remove] 失败:{build_dir}:{e}')
        _write_meta_done('删除 build/ 目录', display_argv, 1)
        audit.record('build', '删除 build/ 目录', str(e), ok=False)
        return _fragment({'success': False, 'message': f'删除失败：{e}'})
    log.info(f'[build-remove] 完成:{build_dir}')
    audit.record('build', '删除 build/ 目录')
    # 顺便在日志末尾留一条 audit 记录(若 build.log 不存在,append 模式会创建)
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'\n[{datetime.now().isoformat(timespec="seconds")}] '
                    f'🗑 已删除 build/ 目录\n')
    except Exception:
        pass
    _write_meta_done('删除 build/ 目录', display_argv, 0)
    return _fragment({'success': True, 'message': 'build/ 目录已删除', 'removed': True})


def render_build_log() -> str:
    """轮询用:返回当前状态 + 日志末尾 64KB。

    前端的 polling 不是真增量(provider 无参拿不到 since-byte),而是「全量
    末尾切片」—— 每次都返回最后 64KB,JS 自己 diff 决定是否替换。日志很长
    时只看末尾即可，看更老内容请打开 data/build/build.log 文件。
    """
    state = get_build_state()
    log_text = _read_log_tail(64 * 1024)
    return _fragment({
        'state': state,
        'log_segments': _ansi_to_segments(log_text),
        'log_size': _log_size(),
    })
