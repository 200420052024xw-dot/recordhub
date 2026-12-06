"""宝塔启动文件：无终端环境下替代 recordhub 命令。

职责只有三件：
1. 把进程工作目录固定到项目根（.env、config、prompts 都按相对路径查找）。
2. 把 src 加入 sys.path，免去 pip install -e .。
3. 默认以 serve 模式启动；命令行后跟参数则透传（如 run.py database init）。
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
sys.path.insert(0, os.path.join(BASE, "src"))

if len(sys.argv) > 1:
    argv = sys.argv[1:]
else:
    argv = ["serve", "--host", "127.0.0.1", "--port", "8100"]

from recordhub.composition.entrypoint import main

raise SystemExit(main(argv))
