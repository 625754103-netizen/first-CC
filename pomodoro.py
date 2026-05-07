"""
Pomodoro Timer - 桌面番茄钟

整体逻辑简述：
1. 用 tkinter 画主界面：模式标签（专注/短休/长休）、圆环进度、大字号倒计时、开始/重置/设置。
2. 倒计时用「主线程 after(1000) 递归」驱动（非阻塞），每秒减 1 秒并刷新 UI。
3. 模式切换：专注结束 → 按「每 N 次专注后一次长休」决定下一段是短休还是长休；休息结束 → 回到专注。
4. 时长与「已完成专注次数」写入脚本同目录的 pomodoro_data.json；关闭窗口时也会保存。
"""
import tkinter as tk
from tkinter import ttk, messagebox
import time
import json
import os
from datetime import datetime
import winsound

# 与脚本同目录，持久化番茄参数与已完成轮数
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pomodoro_data.json")

# 深色主题配色
COLORS = {
    "bg": "#1a1a2e",
    "card": "#16213e",
    "primary": "#e94560",
    "secondary": "#0f3460",
    "text": "#eaeaea",
    "text_dim": "#8899aa",
    "accent": "#4ecca3",
    "warning": "#ffc857",
}


class PomodoroTimer:
    """番茄钟：状态 + UI + 计时 + 读写配置"""

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Pomodoro Timer")
        self.root.geometry("480x640")
        self.root.configure(bg=COLORS["bg"])
        self.root.resizable(False, False)

        # 窗口居中
        self.root.update_idletasks()
        x = (self.root.winfo_screenwidth() - 480) // 2
        y = (self.root.winfo_screenheight() - 640) // 2
        self.root.geometry(f"480x640+{x}+{y}")

        # --- 业务状态（与界面显示对应）---
        self.settings = self.load_settings()
        self.work_min = self.settings.get("work", 25)
        self.break_min = self.settings.get("break", 5)
        self.long_break_min = self.settings.get("long_break", 15)
        self.sessions_before_long = self.settings.get("sessions_before_long", 4)

        self.mode = "work"  # work=专注 | break=短休 | long_break=长休
        self.time_left = self.work_min * 60  # 当前段剩余秒数
        self.running = False  # 是否正在倒计时
        self.paused = False  # 预留：区分暂停与未开始（当前逻辑主要靠 running）
        self.total_seconds = self.work_min * 60  # 本段总秒数，用于算圆环百分比
        self.completed_sessions = 0  # 已完成的专注次数（用于长休节奏）

        # --- 搭界面、首次刷新 ---
        self.setup_styles()
        self.build_ui()
        self.update_display()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.mainloop()

    # ------- ttk 样式（按钮等）-------
    def setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 11, "bold"), padding=8)
        style.map("TButton",
                  background=[("active", COLORS["primary"])],
                  foreground=[("active", "#fff")])

    # ------- 拼装 UI -------
    def build_ui(self):
        main = tk.Frame(self.root, bg=COLORS["bg"])
        main.pack(fill="both", expand=True, padx=30, pady=30)

        # 顶栏：标题 + 已完成专注数
        header = tk.Frame(main, bg=COLORS["bg"])
        header.pack(fill="x", pady=(0, 10))

        tk.Label(header, text="POMODORO", font=("Segoe UI", 14, "bold"),
                 fg=COLORS["primary"], bg=COLORS["bg"]).pack(side="left")

        self.lbl_sessions = tk.Label(header, text="", font=("Segoe UI", 10),
                                     fg=COLORS["text_dim"], bg=COLORS["bg"])
        self.lbl_sessions.pack(side="right")

        # 三个模式标签：点击切换（仅未运行时允许切换，见 switch_mode）
        self.tab_frame = tk.Frame(main, bg=COLORS["bg"])
        self.tab_frame.pack(fill="x", pady=(0, 15))

        self.tabs = {}
        for key, label in [("work", "Work"), ("break", "Break"), ("long_break", "Long")]:
            btn = tk.Label(self.tab_frame, text=label,
                           font=("Segoe UI", 11, "bold"),
                           fg=COLORS["text_dim"], bg=COLORS["card"],
                           padx=16, pady=6, cursor="hand2")
            btn.pack(side="left", padx=4)
            btn.bind("<Button-1>", lambda e, k=key: self.switch_mode(k))
            self.tabs[key] = btn

        # 圆环进度：Canvas 自绘底圈 + 弧 + 中间文字
        self.canvas = tk.Canvas(main, width=280, height=280,
                                bg=COLORS["bg"], highlightthickness=0)
        self.canvas.pack(pady=(5, 5))

        self.progress_arc = None  # 预留变量，当前每次整画布重绘

        # 大时间 + 当前模式文案
        self.lbl_time = tk.Label(main, text="25:00",
                                 font=("Segoe UI", 56, "bold"),
                                 fg=COLORS["text"], bg=COLORS["bg"])
        self.lbl_time.pack(pady=(0, 5))

        self.lbl_mode = tk.Label(main, text="FOCUS TIME",
                                 font=("Segoe UI", 10),
                                 fg=COLORS["text_dim"], bg=COLORS["bg"])
        self.lbl_mode.pack(pady=(0, 15))

        # 开始/暂停、重置、设置
        ctrl = tk.Frame(main, bg=COLORS["bg"])
        ctrl.pack(fill="x")

        self.btn_start = self.make_button(ctrl, "START", self.toggle, COLORS["accent"])
        self.btn_start.pack(side="left", expand=True, padx=5)

        self.btn_reset = self.make_button(ctrl, "RESET", self.reset, COLORS["warning"])
        self.btn_reset.pack(side="left", expand=True, padx=5)

        self.btn_settings = self.make_button(ctrl, "SETTINGS", self.open_settings, COLORS["secondary"])
        self.btn_settings.pack(side="left", expand=True, padx=5)

        # 设置面板：默认不 pack，打开设置时再显示
        self.settings_frame = tk.Frame(main, bg=COLORS["card"], padx=15, pady=15)

    def make_button(self, parent, text, cmd, color):
        return tk.Button(parent, text=text, command=cmd,
                         font=("Segoe UI", 11, "bold"),
                         fg="#fff", bg=color, bd=0,
                         activeforeground="#fff",
                         activebackground=COLORS["primary"],
                         cursor="hand2", padx=10, pady=8)

    # ------- 圆环：根据已过比例 pct 画弧（0~1）-------
    def draw_progress(self, pct):
        self.canvas.delete("all")
        w = 280
        cx, cy, r = w // 2, w // 2, 120

        # 灰色底圈
        self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                                outline=COLORS["secondary"], width=10)

        # 彩色进度弧：从 90°（正上方）顺时针扫 extent 度
        extent = 360 * pct
        start = 90
        self.canvas.create_arc(cx - r, cy - r, cx + r, cy + r,
                               start=start, extent=extent,
                               outline=COLORS["primary"] if self.mode == "work" else COLORS["accent"],
                               width=10, style="arc")

        # 圆心两行字：剩余时间 + 模式简写
        self.canvas.create_text(cx, cy - 12, text=self.format_time(self.time_left),
                                font=("Segoe UI", 32, "bold"),
                                fill=COLORS["text"])
        self.canvas.create_text(cx, cy + 22,
                                text={"work": "FOCUS", "break": "BREAK", "long_break": "LONG BREAK"}[self.mode],
                                font=("Segoe UI", 10),
                                fill=COLORS["text_dim"])

    def update_display(self):
        # 已过比例 = 1 - 剩余/总长；用于圆环从 0 增长到满
        pct = 1 - (self.time_left / self.total_seconds) if self.total_seconds > 0 else 0
        self.draw_progress(pct)
        self.lbl_time.config(text=self.format_time(self.time_left))
        self.lbl_sessions.config(text=f"Completed: {self.completed_sessions}")

        # 高亮当前模式对应的标签
        for key, btn in self.tabs.items():
            if key == self.mode:
                btn.config(fg=COLORS["text"], bg=COLORS["secondary"])
            else:
                btn.config(fg=COLORS["text_dim"], bg=COLORS["card"])

    # ------- 计时与控制 -------
    def format_time(self, secs):
        """秒数转为 MM:SS 字符串"""
        m, s = divmod(int(secs), 60)
        return f"{m:02d}:{s:02d}"

    def toggle(self):
        """开始 ↔ 暂停：同一按钮文案/颜色随状态变"""
        if not self.running:
            self.start()
        else:
            self.pause()

    def start(self):
        if self.time_left <= 0:
            return
        self.running = True
        self.paused = False
        self.btn_start.config(text="PAUSE", bg=COLORS["warning"])
        self.tick()

    def pause(self):
        self.running = False
        self.paused = True
        self.btn_start.config(text="RESUME", bg=COLORS["accent"])

    def reset(self):
        """停表并按当前模式恢复该段默认时长"""
        self.running = False
        self.paused = False
        self.btn_start.config(text="START", bg=COLORS["accent"])
        self.set_time_for_mode()

    def set_time_for_mode(self):
        """根据 self.mode 把 time_left、total_seconds 设为整段长度"""
        if self.mode == "work":
            self.time_left = self.work_min * 60
        elif self.mode == "long_break":
            self.time_left = self.long_break_min * 60
        else:
            self.time_left = self.break_min * 60
        self.total_seconds = self.time_left
        self.update_display()

    def switch_mode(self, mode):
        """点击标签手动切模式；运行中不允许切，避免状态乱"""
        if self.running:
            return
        self.mode = mode
        self.paused = False
        self.btn_start.config(text="START", bg=COLORS["accent"])
        self.set_time_for_mode()

    def tick(self):
        """每秒调用一次：减秒 → 刷新；到 0 则触发 on_complete"""
        if not self.running:
            return
        if self.time_left > 0:
            self.time_left -= 1
            self.update_display()
            self.root.after(1000, self.tick)  # 1 秒后再 tick，不阻塞主线程
        else:
            self.running = False
            self.btn_start.config(text="START", bg=COLORS["accent"])
            self.on_complete()

    def on_complete(self):
        """一段结束：音效 → 算下一段模式 → 弹窗提示"""
        self.play_sound()

        if self.mode == "work":
            # 专注完成：计数 +1，并按「第几次专注」决定是否进长休
            self.completed_sessions += 1
            self.save_settings()
            if self.completed_sessions % self.sessions_before_long == 0:
                next_mode = "long_break"
            else:
                next_mode = "break"
            msg = f"Good job! Time for a {'long break' if next_mode == 'long_break' else 'break'}."
        else:
            # 短休或长休结束 → 回到专注
            next_mode = "work"
            msg = "Break is over! Time to focus."

        self.mode = next_mode
        self.set_time_for_mode()
        self.update_display()

        # 弹窗前置顶，避免被其它窗口挡住
        self.root.attributes("-topmost", True)
        messagebox.showinfo("Pomodoro", msg)
        self.root.attributes("-topmost", False)

    def play_sound(self):
        """Windows 蜂鸣，失败则静默（如无扬声器权限）"""
        try:
            freq, duration = 880, 300
            for _ in range(3):
                winsound.Beep(freq, duration)
                time.sleep(0.1)
        except Exception:
            pass

    # ------- 设置面板：动态生成输入框，Save 写回内存 + JSON -------
    def open_settings(self):
        if self.running:
            return
        self.settings_frame.pack(fill="x", pady=(15, 0))

        for w in self.settings_frame.winfo_children():
            w.destroy()

        fields = [
            ("Work (min)", "work", self.work_min),
            ("Break (min)", "break", self.break_min),
            ("Long Break (min)", "long_break", self.long_break_min),
            ("Sessions before long", "sessions_before_long", self.sessions_before_long),
        ]

        self.setting_vars = {}
        row = 0
        for label, key, val in fields:
            tk.Label(self.settings_frame, text=label,
                     font=("Segoe UI", 10),
                     fg=COLORS["text"], bg=COLORS["card"]).grid(row=row, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=str(val))
            self.setting_vars[key] = var
            entry = tk.Entry(self.settings_frame, textvariable=var, width=8,
                             font=("Segoe UI", 10), bd=1, relief="solid")
            entry.grid(row=row, column=1, padx=(10, 0), pady=3)
            row += 1

        btn_frame = tk.Frame(self.settings_frame, bg=COLORS["card"])
        btn_frame.grid(row=row, column=0, columnspan=2, pady=(10, 0))

        tk.Button(btn_frame, text="Save", command=self.save_settings_from_ui,
                  font=("Segoe UI", 10, "bold"),
                  fg="#fff", bg=COLORS["accent"], bd=0,
                  cursor="hand2", padx=15, pady=4).pack(side="left", padx=5)
        tk.Button(btn_frame, text="Close", command=self.close_settings,
                  font=("Segoe UI", 10, "bold"),
                  fg="#fff", bg=COLORS["secondary"], bd=0,
                  cursor="hand2", padx=15, pady=4).pack(side="left", padx=5)

    def close_settings(self):
        self.settings_frame.pack_forget()

    def save_settings_from_ui(self):
        """从输入框读整数，最小 1；非法则弹错"""
        try:
            self.work_min = max(1, int(self.setting_vars["work"].get()))
            self.break_min = max(1, int(self.setting_vars["break"].get()))
            self.long_break_min = max(1, int(self.setting_vars["long_break"].get()))
            self.sessions_before_long = max(1, int(self.setting_vars["sessions_before_long"].get()))
        except ValueError:
            messagebox.showerror("Error", "Please enter valid numbers.")
            return

        self.settings = {
            "work": self.work_min,
            "break": self.break_min,
            "long_break": self.long_break_min,
            "sessions_before_long": self.sessions_before_long,
        }
        self.save_settings()
        self.set_time_for_mode()
        self.close_settings()
        messagebox.showinfo("Settings", "Settings saved!")

    def load_settings(self):
        """读 JSON；文件不存在或损坏则返回空 dict，后面用默认值"""
        try:
            if os.path.exists(DATA_FILE):
                with open(DATA_FILE, "r") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def save_settings(self):
        """把时长、专注计数、时间戳写入磁盘"""
        try:
            data = {
                "work": self.work_min,
                "break": self.break_min,
                "long_break": self.long_break_min,
                "sessions_before_long": self.sessions_before_long,
                "completed_sessions": self.completed_sessions,
                "updated_at": datetime.now().isoformat(),
            }
            with open(DATA_FILE, "w") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def on_close(self):
        """关窗口：停表并保存，再销毁主窗口"""
        if self.running:
            self.running = False
        self.save_settings()
        self.root.destroy()


if __name__ == "__main__":
    PomodoroTimer()
