#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MoviePilot 核心补丁：中心服务（movie-pilot.org）请求强制 HTTP/1.1

背景
----
「订阅分享」和「工作流分享」两个列表页在 NAS 上会周期性变成「暂无数据」，
但服务端本身是好的（curl 直取 https://movie-pilot.org/subscribe/shares 稳定 200 + 40KB）。

实证（2026-11-29，本机实测）：

* MP 的 nginx access.log 里用户请求是 `200 2`（2 字节 = `[]`），偶发 `499`（客户端等不及断开）
* 容器内对 movie-pilot.org 走 HTTP/2 时：4 次里 1 次 13.2s、1 次握手超时
  （`_ssl.c:993: The handshake operation timed out`，15.27s）；同一时段 HTTP/1.1 全部 0.8~5s 成功
* 这些请求在 v2 里 timeout=15、失败后 `_handle_list_response(None)` 直接返回 `[]`
  → 前端只显示「暂无数据」，不报错，看起来就是「功能失效」

上游 v3 的同一处修复（`app/adapters/external/server.py`，v3.2.16）：
    _async_get / _async_post_json / _async_delete 全部加 `http2=False`，
    类注释写明「中心服务请求统一使用 HTTP/1.1，用于对照验证间歇性请求失败是否与 HTTP/2 链路有关」

本补丁把同样的三处改动打到 v2 的 `app/helper/server.py`。
（同步方法 `_get` / `_post_json` / `_delete` 走 requests，本来就是 HTTP/1.1，无需改动。）

幂等：含标记 netstorm-patch:mp-server-http1 时跳过；三处缺任意一处则报错中断构建。

用法（容器内热修）：
    docker cp patches/50-mp-server-http1.py moviepilot-v2:/tmp/
    docker exec moviepilot-v2 python3 /tmp/50-mp-server-http1.py
    docker restart moviepilot-v2
"""
import io
import os
import re
import sys

APP_ROOT = os.environ.get("MP_APP_ROOT", "/app")
TARGET = os.path.join(APP_ROOT, "app/helper/server.py")
MARK = "netstorm-patch:mp-server-http1"

METHODS = ("_async_get", "_async_post_json", "_async_delete")

ANCHOR = "return await AsyncRequestUtils(\n"
INSERT = "            http2=False,  # %s\n" % MARK


def patch_method(src: str, name: str):
    """
    在指定 async 方法体内的 AsyncRequestUtils( 之后插入 http2=False。
    返回 (new_src, ok)。
    """
    m = re.search(r"\n    async def %s\(" % re.escape(name), src)
    if not m:
        print("ERROR: 未找到方法 %s（上游代码可能已变更）" % name)
        return src, False

    start = m.end()
    idx = src.find(ANCHOR, start)
    if idx == -1 or idx > start + 4000:
        print("ERROR: %s 内未找到 AsyncRequestUtils( 锚点" % name)
        return src, False

    insert_at = idx + len(ANCHOR)
    # 已有 http2 参数（上游已修）则跳过
    if src[insert_at:insert_at + 40].lstrip().startswith("http2="):
        print("SKIP: %s 已带 http2 参数" % name)
        return src, True

    return src[:insert_at] + INSERT + src[insert_at:], True


def main() -> int:
    if not os.path.isfile(TARGET):
        print("ERROR: 目标文件不存在: %s" % TARGET)
        return 1

    with io.open(TARGET, "r", encoding="utf-8") as f:
        src = f.read()

    if MARK in src:
        print("SKIP: 补丁已存在（%s）" % MARK)
        return 0

    for name in METHODS:
        src, ok = patch_method(src, name)
        if not ok:
            return 1

    if src.count(MARK) != len(METHODS):
        print("ERROR: 期望打 %d 处，实际 %d 处" % (len(METHODS), src.count(MARK)))
        return 1

    try:
        compile(src, TARGET, "exec")
    except SyntaxError as e:
        print("ERROR: 替换后语法错误，已放弃写入: %s" % e)
        return 1

    with io.open(TARGET, "w", encoding="utf-8") as f:
        f.write(src)

    print("OK: 中心服务异步请求已改为 HTTP/1.1（%s）" % ", ".join(METHODS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
