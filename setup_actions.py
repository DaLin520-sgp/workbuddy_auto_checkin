#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键把 workbuddy_auto_checkin 部署到你自己的 GitHub（GitHub Actions 版）。

前置（只需做一次）：在终端运行 `gh auth login` 完成浏览器登录。
登录态保存在本机，之后本脚本（或 WorkBuddy）即可复用。

用法：
    python setup_actions.py --check                      # 只做环境预检
    python setup_actions.py                              # 部署（飞书 webhook 可稍后补）
    python setup_actions.py --webhook https://open.feishu.cn/open-apis/bot/v2/hook/xxxx
    python setup_actions.py --repo OWNER/REPO            # 指定目标仓库
    python setup_actions.py --no-trigger                 # 配置但不立即触发验证

安全约定：
  - accessToken 全程不打印、不落盘：复用仓库自带的 refresh_token.py --gh-repo，
    由它把明文 token 经 stdin 交给 gh 写入 Secret。
  - 飞书 webhook 同样经 stdin 传给 gh，不出现在命令行与进程列表。
  - 脚本幂等：任一步失败可直接重跑，已完成的步骤不会重复产生副作用。
"""

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
UPSTREAM = "FXmonkey/workbuddy_auto_checkin"
WORKFLOW_NAME = "Buddy 加油站每日自动化"
HOOK_PREFIX = "https://open.feishu.cn/open-apis/bot/v2/hook/"


def find_gh():
    """gh 可能刚由 winget 安装、尚未进入当前 shell 的 PATH，故主动探测。"""
    found = shutil.which("gh")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    roots = [
        pathlib.Path(local) / "Microsoft" / "WinGet" / "Packages",
        pathlib.Path(local) / "Programs" / "GitHub CLI",
        pathlib.Path("C:/Program Files/GitHub CLI"),
    ]
    for root in roots:
        if root.is_dir():
            for candidate in sorted(root.rglob("gh.exe")):
                return str(candidate)
    return None


GH = find_gh()


def gh_env():
    """让仓库自带脚本内部的 shutil.which('gh') 也能找到 gh。"""
    env = os.environ.copy()
    if GH:
        env["PATH"] = str(pathlib.Path(GH).parent) + os.pathsep + env.get("PATH", "")
    return env


def gh(args, stdin=None, check=True):
    if not GH:
        raise RuntimeError("未找到 gh.exe，请先安装 GitHub CLI")
    proc = subprocess.run(
        [GH] + args,
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=gh_env(),
    )
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0 and check:
        raise RuntimeError("gh 命令失败：%s" % (err or out or "退出码 %d" % proc.returncode))
    return proc.returncode, out, err


def heading(text):
    print("\n" + "=" * 56)
    print(text)
    print("=" * 56)


def precheck():
    heading("环境预检")
    print("Python          :", sys.version.split()[0])
    print("gh CLI          :", GH or "未找到 ✗")
    if not GH:
        return False
    code, out, err = gh(["--version"], check=False)
    print("gh 版本         :", out.splitlines()[0] if out else "读取失败")

    code, out, err = gh(["auth", "status"], check=False)
    logged_in = code == 0
    print("GitHub 登录态   :", "已登录 ✓" if logged_in else "未登录 ✗  → 需要先运行 gh auth login")

    auth_file = pathlib.Path(
        os.environ.get("LOCALAPPDATA", ""), "CodeBuddyExtension", "Data", "Public",
        "auth", "workbuddy-desktop.info",
    )
    print("WorkBuddy 凭据  :", "存在 ✓" if auth_file.is_file() else "缺失 ✗（请先在客户端登录）")
    print("仓库脚本        :", "齐全 ✓" if all(
        (HERE / f).is_file() for f in ("refresh_token.py", "wb_auto.py", "setup_actions.py")
    ) else "缺失 ✗")
    wf = HERE / ".github" / "workflows" / "daily.yml"
    print("定时任务定义    :", "存在 ✓" if wf.is_file() else "缺失 ✗（fork 时别漏了 .github 目录）")
    return logged_in and auth_file.is_file() and wf.is_file()


def main():
    ap = argparse.ArgumentParser(description="一键部署 WorkBuddy 每日签到到 GitHub Actions")
    ap.add_argument("--webhook", help="飞书自定义机器人地址（可稍后用 --webhook 再跑一次补上）")
    ap.add_argument("--repo", help="目标仓库 OWNER/REPO，默认 当前登录用户名/workbuddy_auto_checkin")
    ap.add_argument("--check", action="store_true", help="只做环境预检，不做任何写操作")
    ap.add_argument("--no-trigger", action="store_true", help="配置但不立即触发一次验证")
    args = ap.parse_args()

    if args.check:
        ok = precheck()
        print("\n预检结论：", "全部就绪，可以部署 ✓" if ok else "尚有未完成项，见上方 ✗")
        return 0 if ok else 1

    if not precheck():
        print("\n[中止] 请先完成上方标 ✗ 的项目，再重跑本脚本。")
        print("       最常见的一步：在终端执行  gh auth login  并完成浏览器授权。")
        return 1

    if args.webhook and not args.webhook.startswith(HOOK_PREFIX):
        print("[中止] webhook 地址格式不对，应形如 %sxxxxxxxx" % HOOK_PREFIX)
        return 1

    # 目标仓库
    if args.repo:
        repo = args.repo
    else:
        _, login, _ = gh(["api", "user", "--jq", ".login"])
        repo = "%s/workbuddy_auto_checkin" % login.strip()
    print("\n目标仓库        :", repo, "(注意：必须是你自己账号下的仓库)")

    # 1) Fork（已存在则跳过）
    print("\n[1/6] 检查 / 创建 Fork …")
    code, _, _ = gh(["repo", "view", repo, "--json", "nameWithOwner"], check=False)
    if code == 0:
        print("      仓库已存在，跳过 Fork。")
    else:
        try:
            gh(["repo", "fork", UPSTREAM, "--clone=false"], check=True)
            print("      Fork 完成。")
        except RuntimeError as e:
            print("      Fork 失败：", e)
            print("      可手动在网页 Fork 后重跑本脚本。")
            return 1

    # 2) 写入 WB_ACCESS_TOKEN（token 全程不打印、不落盘）
    print("\n[2/6] 导出登录态并写入 Secret WB_ACCESS_TOKEN …")
    print("      （会拉起本地 WorkBuddy 客户端解密，冷启动可能需要 1~2 分钟）", flush=True)
    proc = subprocess.run(
        [sys.executable, str(HERE / "refresh_token.py"), "--gh-repo", repo],
        cwd=str(HERE), env=gh_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=240,
    )
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or "已写入" not in out:
        print("      写入失败：", (err or out or "退出码 %d" % proc.returncode))
        print("      可手动运行 python refresh_token.py 后到网页填 Secret，再重跑本脚本。")
        return 1
    print("      " + out.splitlines()[-1])

    # 3) 飞书 webhook（可选）
    print("\n[3/6] 飞书推送 Secret …")
    if args.webhook:
        # 不传 --body 时 gh 才从 stdin 读取；"--body -" 会被当作字面量 "-"
        # （与 refresh_token.py 曾踩过的坑相同，会把 Secret 写成单个字符）
        gh(["secret", "set", "FEISHU_WEBHOOK", "--repo", repo],
           stdin=args.webhook.encode("utf-8"))
        print("      FEISHU_WEBHOOK 已写入。")
    else:
        print("      未提供 --webhook，跳过（不影响签到，只是没有飞书卡片）。")
        print("      之后补：python setup_actions.py --webhook <地址>")

    # 4) 启用 Actions（fork 来的仓库默认禁用，这是最容易漏的一步）
    print("\n[4/6] 启用 GitHub Actions …")
    code, _, err = gh(["api", "-X", "PUT", "repos/%s/actions/permissions" % repo,
                       "-f", "enabled=true", "-f", "allowed_actions=all"], check=False)
    print("      Actions 总开关：", "已启用 ✓" if code == 0 else "启用失败（%s）" % err[:120])
    try:
        _, raw, _ = gh(["api", "repos/%s/actions/workflows" % repo])
        wf_id = None
        for w in json.loads(raw).get("workflows", []):
            if w.get("name") == WORKFLOW_NAME:
                wf_id = w.get("id")
                break
        if wf_id:
            code, _, err = gh(["api", "-X", "PUT",
                               "repos/%s/actions/workflows/%s/enable" % (repo, wf_id)],
                              check=False)
            print("      定时任务开关：", "已启用 ✓" if code == 0 else "需手动启用（%s）" % err[:120])
        else:
            print("      未找到 workflow，若刚 Fork 完请稍等片刻再重跑本脚本。")
    except Exception as e:
        print("      定时任务开关：检查失败（%s），可到网页 Actions 页签手动点启用。" % e)

    # 5) 触发一次验证
    print("\n[5/6] 触发一次验证 …")
    if args.no_trigger:
        print("      按 --no-trigger 跳过。")
    else:
        code, _, err = gh(["workflow", "run", WORKFLOW_NAME, "--repo", repo], check=False)
        print("      已触发 ✓" if code == 0 else "触发失败（%s），可到网页点 Run workflow。" % err[:120])

    # 6) 结果
    heading("部署完成")
    print("Actions 页面    : https://github.com/%s/actions" % repo)
    print("Secret 页面     : https://github.com/%s/settings/secrets/actions" % repo)
    print("""
接下来：
  · 等十几秒刷新 Actions 页面，看最新一次运行的日志与 step summary。
  · 页面显示绿色 ≠ 签到成功（猫猫失败不影响整体结论），以日志里的签到结论、
    以及飞书卡片为准。
  · 若定时任务被禁用：进 Actions 页签，点
    "I understand my workflows, go ahead and enable them"。
  · token 约 28 天过期，出现「认证被拒」时重跑一次本脚本即可刷新。

提醒：这是自动领取积分的第三方工具，存在违反平台条款导致账号受限的风险。
""")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.TimeoutExpired:
        print("\n[超时] 解密助手未在 240 秒内返回，可确认客户端正在运行后重试。")
        sys.exit(1)
    except RuntimeError as e:
        print("\n[失败]", e)
        print("若为权限问题，可尝试： gh auth refresh -s repo -s workflow")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(1)
