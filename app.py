# 单机单IP工具 v3
# 逻辑: 有一个IP池子(订阅节点)。打开一个窗口 -> 从池子选一个现在能用、延迟低的IP,
#       该IP从池子剔除(已分配); 打开第二个窗口再选一个。
#       某个窗口IP不通了 -> 从池子选延迟低的IP顶上, 原IP回滚到池子里。
import os, re, sys, threading, subprocess, urllib.request, urllib.parse, json, socket, time, random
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
PORT_BASE = 20000          # 池子里每个节点一个本地端口: PORT_BASE+序号
TEST_URL = "http://www.gstatic.com/generate_204"

class App:
    def __init__(self, root):
        self.root = root
        root.title("单机单IP - IP池自动分配")
        root.geometry("780x580")
        self.proc = None
        self.pool = []             # 池子: [{name, port, state: free/used, latency}]
        self.windows = []          # 已开窗口: [{port, node}]
        self.proxies_block = ""
        self.monitoring = False
        self.lock = threading.Lock()

        top = ttk.Frame(root, padding=8); top.pack(fill="x")
        ttk.Label(top, text="订阅地址").grid(row=0, column=0, sticky="w")
        self.url = ttk.Entry(top, width=70); self.url.insert(0, SUB_URL)
        self.url.grid(row=0, column=1, columnspan=4, sticky="we", padx=4)
        ttk.Button(top, text="拉取IP池", command=self.fetch).grid(row=0, column=5)

        ttk.Label(top, text="池子筛选").grid(row=1, column=0, sticky="w", pady=6)
        self.filter_var = tk.StringVar(value="家宽优先")
        ttk.Combobox(top, textvariable=self.filter_var, width=16,
                     values=["家宽优先", "只用家宽", "只用机房", "全部"]).grid(row=1, column=1, sticky="w")
        self.start_btn = ttk.Button(top, text="启动池子", command=self.toggle)
        self.start_btn.grid(row=1, column=2)
        self.open_btn = ttk.Button(top, text="打开新窗口(自动选IP)", command=self.open_window)
        self.open_btn.grid(row=1, column=3, columnspan=2)
        ttk.Button(top, text="复制全部代理", command=self.copy_all).grid(row=1, column=5)

        self.status = ttk.Label(root, text="先点「拉取IP池」, 再点「启动池子」, 然后点「打开新窗口」", padding=8)
        self.status.pack(fill="x")

        cols = ("win", "port", "node", "latency")
        self.tree = ttk.Treeview(root, columns=cols, show="headings", height=18)
        for c, t, w in [("win", "窗口", 70), ("port", "本地端口", 90),
                        ("node", "分配的IP节点", 380), ("latency", "延迟ms", 90)]:
            self.tree.heading(c, text=t); self.tree.column(c, width=w)
        self.tree.pack(fill="both", expand=True, padx=8)
        ttk.Label(root, text="每个窗口独立IP; IP不通自动从池子换延迟低的, 原IP回滚池子; 全程不用填端口",
                  padding=8).pack(fill="x")

    # ---------- 拉取池子 ----------
    def fetch(self):
        self.status.config(text="拉取订阅中...")
        threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self):
        try:
            req = urllib.request.Request(self.url.get().strip(),
                                         headers={"User-Agent": "Mozilla/5.0"})
            text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
            m = re.search(r"^proxies:\n(.*?)^proxy-groups:", text, re.S | re.M)
            if not m:
                raise ValueError("订阅里没找到 proxies 段")
            self.proxies_block = m.group(1)
            names = re.findall(r"^- name:\s*(.+)$", self.proxies_block, re.M)
            # 池子分两类: 家宽IP / 机房IP, 按节点名后缀分类
            self.pool = [{"name": n, "port": PORT_BASE + i, "state": "free", "latency": None,
                          "kind": "家宽" if "·家宽" in n else "机房"}
                         for i, n in enumerate(names)]
            res = sum(1 for p in self.pool if p["kind"] == "家宽")
            self.root.after(0, lambda: self.status.config(
                text=f"IP池就绪: 家宽 {res} 个 / 机房 {len(self.pool)-res} 个。点「启动池子」"))
        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("拉取失败", str(e)))

    # ---------- 启动内核: 池子每个节点一个本地端口 ----------
    def build_config(self):
        listeners = []
        for item in self.pool:
            listeners.append(
                f"  - name: in-{item['port']}\n    type: mixed\n"
                f"    port: {item['port']}\n    listen: 127.0.0.1\n"
                f"    proxy: \"{item['name']}\"")
        cfg = ("mixed-port: 7890\nallow-lan: false\nmode: rule\nlog-level: warning\n"
               "ipv6: false\nexternal-controller: 127.0.0.1:19090\nproxies:\n"
               + self.proxies_block +
               "listeners:\n" + "\n".join(listeners) + "\n"
               "proxy-groups:\n  - name: PROXY\n    type: select\n    proxies: [DIRECT]\n"
               "rules:\n  - MATCH,DIRECT\n")
        with open(CONFIG, "w", encoding="utf-8") as fh:
            fh.write(cfg)

    def toggle(self):
        if self.proc and self.proc.poll() is None:
            self.monitoring = False
            self.proc.terminate(); self.proc = None
            self.start_btn.config(text="启动池子")
            self.status.config(text="池子已停止")
            return
        if not self.pool:
            messagebox.showwarning("提示", "先拉取IP池"); return
        if not os.path.exists(CORE):
            messagebox.showerror("缺内核",
                "同目录下没有 mihomo.exe。去 https://github.com/MetaCubeX/mihomo/releases "
                "下载 Windows 版, 改名 mihomo.exe 放到本软件同目录。")
            return
        self.build_config()
        self.proc = subprocess.Popen([CORE, "-d", BASE, "-f", CONFIG],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.start_btn.config(text="停止池子")
        self.status.config(text=f"池子已启动({len(self.pool)}个IP)。点「打开新窗口」, 自动选能用且延迟低的IP")
        self.monitoring = True
        threading.Thread(target=self.monitor, daemon=True).start()

    # ---------- 从池子选IP: 测一批空闲IP延迟, 选最低的, 选完剔除 ----------
    def delay_of(self, item):
        try:
            q = urllib.parse.quote(item["name"], safe="")
            url = f"{API}/proxies/{q}/delay?url={urllib.parse.quote(TEST_URL, safe='')}&timeout=4000"
            data = json.loads(urllib.request.urlopen(url, timeout=6).read())
            return data.get("delay")
        except Exception:
            return None

    def _pick_kind(self, kind):
        with self.lock:
            free = [p for p in self.pool if p["state"] == "free" and p["kind"] == kind]
        if not free:
            return None
        sample = free[:60] if len(free) <= 60 else random.sample(free, 60)
        with ThreadPoolExecutor(max_workers=30) as ex:
            delays = list(ex.map(self.delay_of, sample))
        alive = [(d, item) for d, item in zip(delays, sample) if d]
        if not alive:
            return None
        alive.sort(key=lambda x: x[0])
        delay, item = alive[0]
        with self.lock:
            if item["state"] != "free":
                return None
            item["state"] = "used"          # 从池子剔除
            item["latency"] = delay
        return item

    def pick_from_pool(self):
        mode = self.filter_var.get()
        if mode == "只用家宽":
            return self._pick_kind("家宽")
        if mode == "只用机房":
            return self._pick_kind("机房")
        if mode == "全部":
            return self._pick_kind("家宽") or self._pick_kind("机房")
        # 家宽优先: 家宽都不行的时候用机房IP
        item = self._pick_kind("家宽")
        if item:
            return item
        self.root.after(0, lambda: self.status.config(text="家宽IP这批都不通, 改用机房IP..."))
        return self._pick_kind("机房")

    def find_browser(self):
        for c in [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                  os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                  r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]:
            if os.path.exists(c):
                return c
        return None

    def open_window(self):
        if not (self.proc and self.proc.poll() is None):
            messagebox.showwarning("提示", "先启动池子"); return
        browser = self.find_browser()
        if not browser:
            messagebox.showerror("没找到浏览器", "先装 Chrome"); return
        self.status.config(text="从池子选IP中(测延迟)...")
        threading.Thread(target=self._open_window, args=(browser,), daemon=True).start()

    def _open_window(self, browser):
        item = self.pick_from_pool()
        if not item:
            self.root.after(0, lambda: self.status.config(
                text="池子里这批没测到能用的IP, 再点一次打开新窗口换一批测"))
            return
        win_no = len(self.windows) + 1
        self.windows.append({"port": item["port"], "node": item["name"]})
        profile = os.path.join(BASE, "profiles", f"win-{win_no}-{item['port']}")
        os.makedirs(profile, exist_ok=True)
        subprocess.Popen([browser, f"--user-data-dir={profile}",
                          f"--proxy-server=socks5://127.0.0.1:{item['port']}",
                          "--no-first-run", "--no-default-browser-check",
                          "https://ipinfo.io/ip"])
        def show():
            self.tree.insert("", "end", values=(win_no, item["port"], item["name"], item["latency"]))
            free = sum(1 for p in self.pool if p["state"] == "free")
            self.status.config(text=f"窗口{win_no} 已打开, IP={item['name']} 延迟{item['latency']}ms; 池子还剩 {free} 个")
        self.root.after(0, show)

    # ---------- 监控: 窗口IP不通 -> 池子选低延迟顶上, 原IP回滚池子 ----------
    def port_alive(self, port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"\x05\x01\x00")
                if s.recv(2) != b"\x05\x00":
                    return False
                host = b"ipinfo.io"
                s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (80).to_bytes(2, "big"))
                resp = s.recv(10)
                return len(resp) >= 2 and resp[1] == 0
        except Exception:
            return False

    def monitor(self):
        while self.monitoring:
            time.sleep(30)
            if not self.monitoring:
                break
            for idx, win in enumerate(list(self.windows)):
                if self.port_alive(win["port"]):
                    continue
                # 不通: 先从池子选低延迟新IP
                new = self.pick_from_pool()
                if not new:
                    continue
                # 原IP回滚到池子
                with self.lock:
                    for p in self.pool:
                        if p["port"] == win["port"]:
                            p["state"] = "free"
                old_node = win["node"]
                win["port"], win["node"] = new["port"], new["name"]
                # 窗口端口变了, 需要用新端口重开该窗口(旧窗口请手动关)
                browser = self.find_browser()
                if browser:
                    profile = os.path.join(BASE, "profiles", f"win-{idx+1}-{new['port']}")
                    os.makedirs(profile, exist_ok=True)
                    subprocess.Popen([browser, f"--user-data-dir={profile}",
                                      f"--proxy-server=socks5://127.0.0.1:{new['port']}",
                                      "--no-first-run", "--no-default-browser-check",
                                      "https://ipinfo.io/ip"])
                def show(i=idx, w=win, o=old_node, n=new):
                    rows = self.tree.get_children()
                    if i < len(rows):
                        self.tree.item(rows[i], values=(i + 1, w["port"], w["node"], n["latency"]))
                    self.status.config(text=f"窗口{i+1} IP不通({o}), 已换池子低延迟IP({n['name']}), 原IP已回滚池子")
                self.root.after(0, show)

    def copy_all(self):
        lines = [f"socks5://127.0.0.1:{w['port']}" for w in self.windows]
        if lines:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self.status.config(text=f"已复制 {len(lines)} 条代理")

if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
