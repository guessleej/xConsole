"""測試用：代替 MLX 環境裡的 python，把 -c 的程式拿來執行，找得到旁邊那份假的 mlx_lm。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
at = sys.argv.index("-c")
code = sys.argv[at + 1]
sys.argv = ["-c", *sys.argv[at + 2:]]
exec(compile(code, "<-c>", "exec"), {"__name__": "__main__"})
