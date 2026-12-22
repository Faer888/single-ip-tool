# 单机单IP v4 全局分配模式
# 逻辑: 拉取IP池 -> 首次自动测试全部IP延迟(显示剩余未测数量) -> 测完开启全局接管(TUN)
#       电脑上新打开的任何联网窗口/网页/游戏/软件, 新连接自动从池子轮换分配一个IP
#       家宽优先: 池子先用家宽, 家宽都不行用机房
import os, re, sys, threading, subprocess, urllib.request, urllib.parse, json, ctypes, time
import tkinter as tk
from tkinter import ttk, messagebox
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
SUB_URL = "https://faer888.github.io/node-aggregator/clash.yaml"
CORE = os.path.join(getattr(sys, "_MEIPASS", BASE), "mihomo.exe")
if not os.path.exists(CORE):
    CORE = os.path.join(BASE, "mihomo.exe")
CONFIG = os.path.join(BASE, "config.yaml")
API = "http://127.0.0.1:19090"
TEST_URL = "http://www.gstatic.com/generate_204"

class App:
    def __init__(self, root):
        self.root = root
        root.title("单机单IP - 全局自动分配")
        root.geometry("720x520")
        self.proc = None
        self.pool = []
        self.proxies_block = ""
        self.running = False
        top = ttk.Frame(root, padding=8); top.pack(fill="x")
        ttk.Label(top, text="订阅地址").grid(row=0, column=0, sticky="w")
        self.url = ttk.Entry(top, width=66); self.url.insert(0, SUB_URL)
        self.url.grid(row=0, column=1, columnspan=3, sticky="we", padx=4)
        ttk.Label(top, text="IP分类").grid(row=1, column=0, sticky="w", pady=8)
        self.mode = tk.StringVar(value="家宽优先")
        ttk.Combobox(top, textvariable=self.mode, width=14,
                     values=["家宽优先", "只用家宽", "只用机房", "全部"]).grid(row=1, column=1, sticky="w")
        self.btn = ttk.Button(top, text="启动(拉池+测延迟+全局分配)", command=self.toggle)
        self.btn.grid(row=1, column=2, columnspan=2)
        self.status = ttk.Label(root, text="点启动后: 自动拉取IP池 -> 测试全部IP延迟 -> 开启全局分配。需要管理员权限",
                                padding=8, wraplength=680)
        self.status.pack(fill="x")
        self.progress = ttk.Progressbar(root, maximum=100)
        self.progress.pack(fill="x", padx=8)
        self.remain = ttk.Label(root, text="", padding=8)
        self.remain.pack(fill="x")
        cols = ("node", "kind", "latency")
        self.tree = ttk.Treeview(root, columns=cols, show="headings", height=16)
        for c, t, w in [("node", "可用IP节点(按延迟排序)", 420), ("kind", "类型", 80), ("latency", "延迟ms", 90)]:
            self.tree.heading(c, text=t); self.tree.column(c, width=w)
        self.tree.pack(fill="both", expand=True, padx=8)
        ttk.Label(root, text="开启后: 电脑新打开的网页/游戏/软件, 新连接自动轮换分配池子IP; 国内流量直连不走池子",
                  padding=8).pack(fill="x")

    def set_status(self, msg):
        self.root.after(0, lambda: self.status.config(text=msg))

    def toggle(self):
        if self.running:
            self.stop(); return
        if not self.is_admin():
            messagebox.showwarning("需要管理员权限",
                "全局分配要接管电脑网络, 必须以管理员身份运行。\n右键 SingleIP.exe -> 以管理员身份运行")
            return
        if not os.path.exists(CORE):
            messagebox.showerror("缺内核", "没找到 mihomo.exe"); return
        self.running = True
        self.btn.config(text="停止")
        threading.Thread(target=self.run_all, daemon=True).start()

    def is_admin(self):
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def stop(self):
        self.running = False
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None
        self.btn.config(text="启动(拉池+测延迟+全局分配)")
        self.set_status("已停止, 电脑网络恢复正常")

    def fetch_pool(self):
        req = urllib.request.Request(self.url.get().strip(), headers={"User-Agent": "Mozilla/5.0"})
        text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
        m = re.search(r"^proxies:\n(.*?)^proxy-groups:", text, re.S | re.M)
        if not m:
            raise ValueError("订阅里没找到 proxies 段")
        self.proxies_block = m.group(1)
        names = re.findall(r"^- name:\s*(.+)$", self.proxies_block, re.M)
        self.pool = [{"name": n, "kind": "家宽" if "·家宽" in n else "机房", "latency": None}
                     for n in names]

    def write_config(self, tun, alive_names):
        if tun:
            head = ("mixed-port: 7890\nallow-lan: false\nmode: rule\nlog-level: warning\n"
                    "ipv6: false\nexternal-controller: 127.0.0.1:19090\n"
                    "tun:\n  enable: true\n  stack: mixed\n  auto-route: true\n"
                    "  auto-detect-interface: true\n  dns-hijack: [any:53]\n"
                    "dns:\n  enable: true\n  enhanced-mode: fake-ip\n"
                    "  fake-ip-range: 198.18.0.1/16\n  nameserver: [223.5.5.5, 8.8.8.8]\n")
            group = ("proxy-groups:\n  - name: POOL\n    type: load-balance\n"
                     "    strategy: round-robin\n"
                     f"    url: {TEST_URL}\n    interval: 60\n    proxies:\n"
                     + "".join(f"      - \"{n}\"\n" for n in alive_names))
            rules = "rules:\n  - GEOIP,CN,DIRECT\n  - MATCH,POOL\n"
        else:
            head = ("mixed-port: 7890\nallow-lan: false\nmode: rule\nlog-level: warning\n"
                    "ipv6: false\nexternal-controller: 127.0.0.1:19090\n")
            group = "proxy-groups:\n  - name: PROXY\n    type: select\n    proxies: [DIRECT]\n"
            rules = "rules:\n  - MATCH,DIRECT\n"
        with open(CONFIG, "w", encoding="utf-8") as fh:
            fh.write(head + "proxies:\n" + self.proxies_block + group + rules)

    def start_core(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self.proc = subprocess.Popen([CORE, "-d", BASE, "-f", CONFIG],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(2)

    def delay_of(self, item):
        try:
            q = urllib.parse.quote(item["name"], safe="")
            url = f"{API}/proxies/{q}/delay?url={urllib.parse.quote(TEST_URL, safe='')}&timeout=4000"
            data = json.loads(urllib.request.urlopen(url, timeout=6).read())
            return data.get("delay")
        except Exception:
            return None

    def run_all(self):
        try:
            self.set_status("拉取IP池中...")
            self.fetch_pool()
            res = sum(1 for p in self.pool if p["kind"] == "家宽")
            self.set_status(f"IP池拉取完成: 家宽 {res} 个 / 机房 {len(self.pool)-res} 个。启动测延迟...")
            self.write_config(tun=False, alive_names=[])
            self.start_core()
            total = len(self.pool)
            done = [0]
            def test(item):
                item["latency"] = self.delay_of(item)
                done[0] += 1
                remain = total - done[0]
                self.root.after(0, lambda r=remain, d=done[0]: (
                    self.remain.config(text=f"延迟测试中: 已测 {d}/{total}, 还剩 {r} 个IP没测试"),
                    self.progress.config(value=d * 100 / total)))
                return item
            with ThreadPoolExecutor(max_workers=50) as ex:
                list(ex.map(test, self.pool))
            if not self.running:
                return
            alive = [p for p in self.pool if p["latency"]]
            alive.sort(key=lambda p: p["latency"])
            self.root.after(0, lambda: self.remain.config(
                text=f"延迟测试完成: {total} 个IP里 {len(alive)} 个能用"))
            mode = self.mode.get()
            res_alive = [p for p in alive if p["kind"] == "家宽"]
            dc_alive = [p for p in alive if p["kind"] == "机房"]
            if mode == "只用家宽":
                chosen = res_alive
            elif mode == "只用机房":
                chosen = dc_alive
            elif mode == "全部":
                chosen = alive
            else:
                chosen = res_alive if res_alive else dc_alive
            if not chosen:
                self.set_status("池子里没有能用的IP, 换个分类或等订阅更新再试")
                self.running = False
                self.root.after(0, lambda: self.btn.config(text="启动(拉池+测延迟+全局分配)"))
                return
            def show():
                for row in self.tree.get_children():
                    self.tree.delete(row)
                for p in chosen:
                    self.tree.insert("", "end", values=(p["name"], p["kind"], p["latency"]))
            self.root.after(0, show)
            self.set_status(f"开启全局分配: {len(chosen)} 个可用IP轮换...")
            self.write_config(tun=True, alive_names=[p["name"] for p in chosen])
            self.start_core()
            self.set_status(f"全局分配已开启: 电脑新打开的网页/游戏/软件, 新连接自动轮换分配这 {len(chosen)} 个IP")
        except Exception as e:
            self.set_status(f"出错: {e}")
            self.running = False
            self.root.after(0, lambda: self.btn.config(text="启动(拉池+测延迟+全局分配)"))

if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
