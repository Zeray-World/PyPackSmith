# -*- coding: utf-8 -*-
"""一键修复并回归验证：01 清理误删、10 旧 EXE 丢失、32 误认旧产物。

放在项目根目录直接运行（python -B 一键修复.py）：
- 旧代码：幂等补齐三处修复后自检；
- 已修代码：跳过修改，直接自检。
只使用本脚本所在目录的相对位置，不写死盘符或用户名。
"""
import ast
import importlib.util
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
APP_FILE = ROOT / 'PY脚本打包器.py'
LIGHT_FILE = ROOT / 'light_stub.py'

CORE = r'''def _product_signature(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _snapshot_products(distpath):
    """记录打包前已有 exe 的 (mtime_ns, size)，避免把旧文件当本次产物。"""
    snap = {}
    if not distpath or not os.path.isdir(distpath):
        return snap
    try:
        for entry in os.listdir(distpath):
            full = os.path.join(distpath, entry)
            candidates = []
            if os.path.isfile(full) and entry.lower().endswith('.exe'):
                candidates.append(full)
            elif os.path.isdir(full):
                candidates.append(os.path.join(full, entry + '.exe'))
            for cand in candidates:
                sig = _product_signature(cand)
                if sig is not None:
                    snap[os.path.normcase(cand)] = sig
    except OSError:
        pass
    return snap


def _dir_entries(path):
    try:
        return set(os.listdir(path))
    except OSError:
        return set()


def locate_product(distpath, name, onefile, since=0, before=None):
    """
    找打包产物。.spec 模式下列表里的名字可能跟界面填的不一样,
    所以最后兜一层: 输出目录里最新的那个 exe / 文件夹。

    since: 本次构建开始的 unix 时间；before: 构建前产物快照。精确匹配和
    兜底都只认本次新建或内容有变化的文件，绝不拿旧程序冒充成功。
    """
    if not distpath or not os.path.isdir(distpath):
        return None

    floor = (since - 2) if since else 0

    def _fresh(path):
        if not path or not os.path.isfile(path):
            return False
        try:
            if since and os.path.getmtime(path) < floor:
                return False
        except OSError:
            return False
        if before is not None:
            sig = _product_signature(path)
            if sig is None or before.get(os.path.normcase(path)) == sig:
                return False
        return True

    exact = output_target(distpath, name, onefile)
    if _fresh(exact):
        return exact

    for cand in (os.path.join(distpath, name + '.exe'),
                 os.path.join(distpath, name, name + '.exe')):
        if _fresh(cand):
            return cand

    newest, newest_ts = None, -1
    try:
        for entry in os.listdir(distpath):
            full = os.path.join(distpath, entry)
            if os.path.isfile(full) and entry.lower().endswith('.exe'):
                ts = os.path.getmtime(full)
                if _fresh(full) and ts > newest_ts:
                    newest, newest_ts = full, ts
            elif os.path.isdir(full):
                inner = os.path.join(full, entry + '.exe')
                if os.path.isfile(inner):
                    ts = os.path.getmtime(inner)
                    if _fresh(inner) and ts > newest_ts:
                        newest, newest_ts = inner, ts
    except OSError:
        pass
    return newest


def cleanup_temp(workpath, log, owned=True, product_name='',
                 before_entries=None, protected=()):
    """清理构建临时目录。

    owned=False 表示这个目录是用户自己在「高级 → 临时构建目录」里指定的，
    里面可能有别的东西 —— 绝不整体删除，也绝不碰构建前就有的条目或输入文件。
    """
    if not workpath or not os.path.isdir(workpath):
        return

    wp_abs = os.path.normcase(os.path.abspath(workpath))
    protected_abs = {os.path.normcase(os.path.abspath(p))
                     for p in protected if p}
    # 输入文件在目录内时绝不能把整棵目录端掉（含盘符根目录保护）
    drive_root = os.path.normcase(os.path.splitdrive(wp_abs)[0] + os.sep)
    can_rmtree = (owned and wp_abs != drive_root
                  and not any(p.startswith(wp_abs + os.sep)
                              for p in protected_abs))

    if can_rmtree:
        try:
            shutil.rmtree(workpath, ignore_errors=True)
            log(f'[清理] 已删除构建临时目录: {workpath}')
        except Exception as exc:
            log(f'[警告] 清理临时目录失败: {exc}')
        return

    removed = []
    # 没有构建前快照时宁可不删，也不能猜哪些目录是用户的
    if product_name and before_entries is not None:
        for cand in (os.path.join(workpath, product_name),
                     os.path.join(workpath, product_name + '.spec')):
            top = os.path.relpath(cand, workpath).split(os.sep)[0]
            cand_abs = os.path.normcase(os.path.abspath(cand))
            if top in before_entries or cand_abs in protected_abs:
                continue
            if cand_abs == wp_abs or not cand_abs.startswith(wp_abs + os.sep):
                continue
            try:
                if os.path.islink(cand):
                    continue
                if os.path.isdir(cand):
                    shutil.rmtree(cand, ignore_errors=True)
                    if not os.path.exists(cand):
                        removed.append(cand)
                elif os.path.isfile(cand):
                    os.remove(cand)
                    removed.append(cand)
            except OSError:
                pass
    if removed:
        log('[清理] 已删除本次构建的中间文件: '
            + ', '.join(os.path.basename(p) for p in removed))
    else:
        log(f'[清理] 保留你指定的构建目录: {workpath}')
'''

OLD_LIGHT = '''        # ── 落地 ──
        if os.path.exists(final_exe):
            try:
                os.remove(final_exe)
            except OSError:
                return None, f'旧的 exe 正在运行，先关掉它再打包: {final_exe}'
        shutil.copy2(out_tmp, final_exe)
'''
NEW_LIGHT = '''        # ── 落地：先完整写到输出目录的临时文件，再原子替换；失败不动旧版 ──
        fd, staged_exe = tempfile.mkstemp(
            prefix='.' + name + '.', suffix='.tmp', dir=out_dir)
        os.close(fd)
        try:
            shutil.copy2(out_tmp, staged_exe)
            try:
                os.replace(staged_exe, final_exe)
            except PermissionError:
                return None, f'旧的 exe 正在运行，先关掉它再打包: {final_exe}'
        finally:
            if os.path.exists(staged_exe):
                try:
                    os.remove(staged_exe)
                except OSError:
                    pass
'''


def _replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f'{label}: 预期匹配 1 处，实际 {count} 处（代码版本可能不同）')
    return text.replace(old, new, 1)


def apply_fixes():
    changed = []
    src = APP_FILE.read_text(encoding='utf-8')
    if not ('def _snapshot_products(' in src and 'before_entries=None' in src):
        tree = ast.parse(src)
        funcs = {n.name: n for n in tree.body
                 if isinstance(n, ast.FunctionDef)}
        lines = src.splitlines(keepends=True)
        start = funcs['locate_product'].lineno - 1
        end = funcs['cleanup_temp'].end_lineno
        src = ''.join(lines[:start]) + CORE + '\n\n' + ''.join(lines[end:])
        changed.append('产物定位/安全清理函数')

    if 'dist_before = _snapshot_products(distpath)' not in src:
        src = _replace_once(
            src,
            "        try:\n            os.makedirs(distpath, exist_ok=True)\n",
            "        try:\n            os.makedirs(distpath, exist_ok=True)\n"
            "            dist_before = _snapshot_products(distpath)\n",
            '输出快照')
        old_mk = "            if not _mk(tmp):\n                return\n"
        if src.count(old_mk) != 2:
            raise RuntimeError('构建目录快照锚点数量异常')
        src = src.replace(
            old_mk,
            old_mk + "            work_before = _dir_entries(tmp)\n")
        src = _replace_once(
            src,
            "            'workpath_owned': not bool(self.workpath_var.get().strip()),\n",
            "            'workpath_owned': not bool(self.workpath_var.get().strip()),\n"
            "            'workpath_before': work_before,\n"
            "            'dist_before': dist_before,\n",
            '构建元数据快照')
        src = _replace_once(
            src,
            "            cleanup_temp(meta.get('workpath'), self._queue_log,\n"
            "                         meta.get('workpath_owned', True), meta.get('name', ''))\n",
            "            cleanup_temp(meta.get('workpath'), self._queue_log,\n"
            "                         meta.get('workpath_owned', True), meta.get('name', ''),\n"
            "                         meta.get('workpath_before'), (meta.get('entry'),))\n",
            '清理参数')
        src = _replace_once(
            src,
            "            target = locate_product(meta.get('distpath', ''), meta.get('name', ''),\n"
            "                                    meta.get('onefile', True),\n"
            "                                    meta.get('started', 0))\n",
            "            target = locate_product(meta.get('distpath', ''), meta.get('name', ''),\n"
            "                                    meta.get('onefile', True),\n"
            "                                    meta.get('started', 0),\n"
            "                                    meta.get('dist_before'))\n",
            '产物定位参数')
        changed.append('构建流程接线')

    ast.parse(src)
    if changed:
        APP_FILE.write_text(src, encoding='utf-8')

    lsrc = LIGHT_FILE.read_text(encoding='utf-8')
    if OLD_LIGHT in lsrc:
        lsrc = lsrc.replace(OLD_LIGHT, NEW_LIGHT, 1)
        LIGHT_FILE.write_text(lsrc, encoding='utf-8')
        changed.append('轻量原子替换')
    elif NEW_LIGHT.strip() not in lsrc:
        raise RuntimeError('light_stub.py 落地代码块既非旧版也非已修复版，未改动')

    if changed:
        print('[一键修复] 已应用：' + '、'.join(changed))
    else:
        print('[一键修复] 三处修复均已存在，跳过修改')


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_checks():
    app = _load_module('_pypacksmith_check', APP_FILE)
    light = _load_module('_light_stub_check', LIGHT_FILE)
    noop = lambda *_a, **_k: None

    with tempfile.TemporaryDirectory(prefix='pypack_fix_check_') as td:
        base = Path(td)

        # ── 01：六组清理分支 ──
        # 1) 非自建目录 + demo 目录和 demo.spec 都已存在：都不删
        w1 = base / 'w1'
        (w1 / 'demo').mkdir(parents=True)
        (w1 / 'demo' / 'user.txt').write_text('keep', encoding='utf-8')
        (w1 / 'demo.spec').write_text('user spec', encoding='utf-8')
        b1 = app._dir_entries(str(w1))
        (w1 / 'demo' / 'new_part').write_text('build', encoding='utf-8')
        app.cleanup_temp(str(w1), noop, False, 'demo', b1, (str(w1 / 'demo.spec'),))
        assert (w1 / 'demo.spec').read_text(encoding='utf-8') == 'user spec'
        assert (w1 / 'demo' / 'user.txt').exists() and (w1 / 'demo' / 'new_part').exists()

        # 2) 非自建目录 + 本次新建 demo/ 和新 spec：删中间目录，绝不删输入 spec
        w2 = base / 'w2'
        w2.mkdir()
        (w2 / 'demo.spec').write_text('input spec', encoding='utf-8')
        b2 = app._dir_entries(str(w2))
        (w2 / 'demo').mkdir()
        (w2 / 'demo' / 'part').write_text('x', encoding='utf-8')
        (w2 / 'demo_out.spec').write_text('out', encoding='utf-8')
        app.cleanup_temp(str(w2), noop, False, 'demo', b2, (str(w2 / 'demo.spec'),))
        assert (w2 / 'demo.spec').exists() and not (w2 / 'demo').exists()

        # 3) 非自建目录 + 新生成的同名 spec（非入口）可清理，但预存同名 spec 不删
        w3 = base / 'w3'
        w3.mkdir()
        b3 = app._dir_entries(str(w3))
        (w3 / 'demo.spec').write_text('generated', encoding='utf-8')
        app.cleanup_temp(str(w3), noop, False, 'demo', b3, ())
        assert not (w3 / 'demo.spec').exists()
        app.cleanup_temp(str(w3), noop, False, 'demo', None, ())
        assert not (w3 / 'demo.spec').exists()

        # 4) 自建目录正常整删，外部输入不受影响
        w4 = base / 'w4'
        w4.mkdir()
        outside = base / 'outside.py'
        outside.write_text('print(1)', encoding='utf-8')
        app.cleanup_temp(str(w4), noop, True, 'demo', set(), (str(outside),))
        assert not w4.exists() and outside.exists()

        # 5) 误标 owned=True 但目录里有受保护输入：拒绝整删，输入仍在
        w5 = base / 'w5'
        w5.mkdir()
        inp5 = w5 / 'demo.spec'
        inp5.write_text('spec', encoding='utf-8')
        b5 = set()
        (w5 / 'demo').mkdir()
        app.cleanup_temp(str(w5), noop, True, 'demo', b5, (str(inp5),))
        assert inp5.exists() and not (w5 / 'demo').exists()

        # 6) 走 _finish_build 的取消与成功分支（原始复现路径）
        app_mod = app
        fake_cls = app_mod.PackerApp
        for cancelled in (True, False):
            w6 = base / ('finish_cancel' if cancelled else 'finish_ok')
            w6.mkdir()
            spec_in = w6 / 'demo.spec'
            spec_in.write_text('spec', encoding='utf-8')
            before_entries = app._dir_entries(str(w6))
            (w6 / 'demo').mkdir()  # 本次构建才生成的中间目录
            dist = base / ('dist_cancel' if cancelled else 'dist_ok')
            dist.mkdir()
            now = time.time()
            new_exe = dist / 'new.exe'
            new_exe.write_bytes(b'new')
            os.utime(new_exe, (now + 5, now + 5))

            fake = fake_cls.__new__(fake_cls)
            fake._building = True
            fake._queue_log = noop
            fake._log = noop
            fake._drain_logs = noop
            fake._hide_progress = noop
            fake._verify_output = noop
            fake.test_run_var = type('V', (), {'get': lambda self: False})()
            fake._build_meta = {
                'entry': str(spec_in), 'name': 'demo', 'distpath': str(dist),
                'onefile': True, 'workpath': str(w6), 'workpath_owned': False,
                'workpath_before': before_entries, 'dist_before': {},
                'started': now, 'uac_admin': False, 'test_run': False,
            }
            old_startfile = getattr(os, 'startfile', None)
            old_info = app.messagebox.showinfo
            try:
                os.startfile = noop
                app.messagebox.showinfo = noop
                fake_cls._finish_build(fake, not cancelled, '' if not cancelled else '用户取消', cancelled)
            finally:
                if old_startfile is not None:
                    os.startfile = old_startfile
                app.messagebox.showinfo = old_info
            assert spec_in.exists() and w6.exists()
            assert not (w6 / 'demo').exists(), '本次新建的中间目录应被清理'

        # ── 10：轻量落地原子替换，失败保留旧 EXE ──
        entry_py = base / 'hello.py'
        entry_py.write_text('print("hi")\n', encoding='utf-8')
        out_dir = base / 'light_out'
        out_dir.mkdir()
        final_exe = out_dir / 'hello.exe'
        final_exe.write_bytes(b'OLD_EXE')
        old_find_csc = light.find_csc
        old_run = light._run
        old_mkdir = light._make_workdir
        counter = [0]

        def fake_mkdir(_log):
            counter[0] += 1
            p = base / f'cbuild_{counter[0]}'
            p.mkdir()
            return str(p)

        def fake_compile(cmd, **_kw):
            out_arg = next(a for a in cmd if a.startswith('/out:'))
            Path(out_arg[5:]).write_bytes(b'NEW_EXE')
            return 0, ''

        def run_light():
            return light.build(str(entry_py), str(out_dir), 'hello', log=noop)

        try:
            light.find_csc = lambda: 'fake_csc.exe'
            light._make_workdir = fake_mkdir
            light._run = fake_compile

            # 编译成功但复制写满：旧文件不动、无 .tmp 残留
            old_copy2 = light.shutil.copy2
            def fail_copy(*_a, **_k):
                raise OSError('模拟磁盘空间不足')
            light.shutil.copy2 = fail_copy
            try:
                got, err = run_light()
            finally:
                light.shutil.copy2 = old_copy2
            assert got is None and err and final_exe.read_bytes() == b'OLD_EXE'
            assert not list(out_dir.glob('*.tmp'))

            # 原子替换被占用：旧文件不动、无 .tmp 残留
            old_replace = light.os.replace
            def fail_replace(*_a, **_k):
                raise PermissionError('模拟旧 exe 正在运行')
            light.os.replace = fail_replace
            try:
                got, err = run_light()
            finally:
                light.os.replace = old_replace
            assert got is None and err and final_exe.read_bytes() == b'OLD_EXE'
            assert not list(out_dir.glob('*.tmp'))

            # 正常成功：新文件完整替换，临时文件清空
            got, err = run_light()
            assert got == str(final_exe) and err is None
            assert final_exe.read_bytes() == b'NEW_EXE'
            assert not list(out_dir.glob('*.tmp'))
        finally:
            light.find_csc = old_find_csc
            light._run = old_run
            light._make_workdir = old_mkdir

        # ── 32：spec 实际出 new.exe，旧 demo.exe 不得冒充 ──
        dist32 = base / 'dist32'
        dist32.mkdir()
        old_exe = dist32 / 'demo.exe'
        old_exe.write_bytes(b'old')
        os.utime(old_exe, (1, 1))
        assert app.locate_product(str(dist32), 'demo', True, since=499) is None

        snap32 = app._snapshot_products(str(dist32))
        new32 = dist32 / 'new.exe'
        new32.write_bytes(b'brand new')
        found = app.locate_product(str(dist32), 'demo', True, since=time.time(), before=snap32)
        assert found and os.path.normcase(found) == os.path.normcase(str(new32))

        # 同名 demo.exe 被本次真正覆盖时仍应识别；未动时则拒绝
        assert app.locate_product(str(dist32), 'demo', True, since=0, before=snap32) == str(new32)
        os.utime(old_exe, (time.time() + 10, time.time() + 10))
        assert app.locate_product(str(dist32), 'demo', True, since=0, before=snap32) == str(old_exe)

    print('[自检通过] 01 六组清理分支、10 旧 EXE 保护（写满/占用/成功）、32 产物新鲜度全部通过')


if __name__ == '__main__':
    apply_fixes()
    run_checks()
