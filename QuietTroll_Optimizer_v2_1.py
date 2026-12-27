"""Windows 10/11, Python 3.9+ with Tk. No external dependencies."""
import csv
import ctypes as c
import math
import os
import queue
import socket
import threading
import time
import tkinter as tk
from collections import Counter
from datetime import datetime
from tkinter import filedialog, messagebox

HOSTS = {"1.1.1.1": ("Cloudflare", "#52e0cc"), "8.8.8.8": ("Google", "#ffae63")}
BG, PANEL, FG, MUTED = "#0e1118", "#191f2c", "#edf3ff", "#a6b3ca"
RED = "#ff627a"


class Stats:
    def __init__(self):
        self.hist = Counter()
        self.sent = self.ok = self.total = self.diff = self.pairs = 0
        self.last = None

    def add(self, ms):
        self.sent += 1
        if ms is not None:
            self.hist[ms] += 1
            self.ok += 1
            self.total += ms
            if self.last is not None:
                self.pairs += 1
                self.diff += abs(ms - self.last)
        self.last = ms

    def percentile(self, p):
        rank = math.ceil(self.ok * p / 100)
        for ms in sorted(self.hist):
            rank -= self.hist[ms]
            if rank <= 0:
                return ms

    def values(self):
        loss = f"{100*(self.sent-self.ok)/self.sent:.2f}%" if self.sent else "—"
        jitter = f"{self.diff/self.pairs:.2f}" if self.pairs else "—"
        return (self.last if self.last is not None else "—", min(self.hist, default="—"),
                f"{self.total/self.ok:.2f}" if self.ok else "—", max(self.hist, default="—"),
                jitter, loss, self.percentile(95) if self.ok else "—",
                self.percentile(99) if self.ok else "—", self.sent)


def ping(ip):
    # First three DWORDs in ICMP_ECHO_REPLY: Address, Status, RoundTripTime.
    api = c.WinDLL("iphlpapi.dll", use_last_error=True)
    ptr, dword, word = c.c_void_p, c.c_uint32, c.c_uint16
    create, send, close = api.IcmpCreateFile, api.IcmpSendEcho, api.IcmpCloseHandle
    create.argtypes, create.restype = [], ptr
    close.argtypes, close.restype = [ptr], c.c_int
    send.argtypes = [ptr, dword, ptr, word, ptr, ptr, dword, dword]
    send.restype = dword
    handle = create()
    if handle in (None, ptr(-1).value):
        raise c.WinError(c.get_last_error())
    try:
        dest = int.from_bytes(socket.inet_aton(ip), "little")
        buf = c.create_string_buffer(512)
        data = c.create_string_buffer(b"Q" * 32)
        n = send(handle, dest, data, 32, None, buf, len(buf), 900)
        if not n:
            status = c.get_last_error()
        else:
            _, status, ms = (dword * 3).from_buffer(buf)
            if status == 0:
                return ms, "OK"
        if status == 11010:
            return None, "timeout"
        if status in (11002, 11003, 11004, 11005, 11009, 11013, 11014, 11015, 11018):
            return None, f"ICMP {status}"
        raise c.WinError(status)
    finally:
        close(handle)


def monitor(stop, out):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        while not stop.is_set():
            start = time.monotonic()
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            try:
                results = list(pool.map(ping, HOSTS))
            except Exception as exc:
                out.put(str(exc))
                return
            out.put((stamp, results))
            stop.wait(max(0, 1 - (time.monotonic() - start)))


class Monitor:
    def __init__(self, root):
        self.root = root

        root.configure(bg=BG)


        self.stop = None
        self.rows = []
        self.labels = []
        self.stats = [Stats(), Stats()]
        bar = tk.Frame(root, bg=BG)
        bar.pack(fill="x", padx=22, pady=16)
        self.label(bar, "PING", FG, 16, BG).pack(side="left")
        self.state = self.label(bar, "Готов к запуску", MUTED, 10, BG)
        self.state.pack(side="left", padx=15)
        for title, cmd in [("Экспорт CSV", self.export), ("Сброс", self.reset), ("Старт", self.toggle)]:
            btn = tk.Button(bar, text=title, command=cmd, relief="flat", fg=FG, bg=PANEL,
                            font=("Segoe UI", 10, "bold"), padx=15, pady=5, cursor="hand2")
            btn.pack(side="right", padx=4)
        self.button = btn
        for ip, (name, color) in HOSTS.items():
            box = tk.Frame(root, bg=PANEL, padx=10, pady=8)
            box.pack(fill="x", padx=22, pady=4)
            head = self.label(box, f"●  {name}    {ip}", color, 11)
            head.grid(row=0, column=0, columnspan=9, sticky="w")
            values = []
            for j, title in enumerate(("Сейчас", "Мин.", "Среднее", "Макс.", "Джиттер", "Потери", "P95", "P99", "Запросы")):
                box.columnconfigure(j, weight=1, uniform="metric")
                self.label(box, title, MUTED, 10).grid(row=1, column=j)
                val = self.label(box, "—", FG, 13)
                val.grid(row=2, column=j)
                values.append(val)
            self.labels.append((head, values))
        self.label(root, "Задержка, мс    /    последние 120 замеров", FG, 11, BG).pack(anchor="w", padx=22, pady=6)
        self.canvas = tk.Canvas(root, bg=PANEL, highlightthickness=0, height=150)
        self.canvas.pack(fill="both", expand=True, padx=22)
        self.canvas.bind("<Configure>", self.draw)
        self.label(root, "ICMP каждую секунду   •   Тайм-аут 900 мс   •   × без ответа   •   Статистика за весь сеанс",
                   MUTED, 10, BG).pack(pady=10)

        self.refresh()
        self.tick()

    @staticmethod
    def label(parent, text, color, size, bg=PANEL):
        return tk.Label(parent, text=text, fg=color, bg=bg,
                        font=("Segoe UI", size, "bold" if size > 10 else "normal"))

    def close(self):
        if self.stop:
            self.stop.set()
        self.root.destroy()

    def toggle(self):
        if self.stop:
            self.stop.set()
            self.stop = None
            self.button.config(text="Продолжить", bg="#235957")
            self.state.config(text="Пауза")
        else:
            self.stop = threading.Event()
            for s in self.stats:
                s.last = None
            self.out = queue.Queue()
            threading.Thread(target=monitor, args=(self.stop, self.out), daemon=True).start()
            self.button.config(text="Пауза", bg="#96364d")
            self.state.config(text="●  Идёт замер")

    def reset(self):
        if self.rows and not messagebox.askyesno("Сброс", "Очистить все замеры текущего сеанса?"):
            return
        if self.stop:
            self.toggle()
        self.rows.clear()
        self.stats = [Stats(), Stats()]
        self.button.config(text="Старт")
        self.state.config(text="Готов к запуску")
        self.refresh()

    def tick(self):
        while self.stop and not self.out.empty():
            item = self.out.get_nowait()
            if isinstance(item, str):
                self.toggle()
                messagebox.showerror("Ошибка Windows ICMP", item)
                break
            self.rows.append(item)
            for s, (ms, _) in zip(self.stats, item[1]):
                s.add(ms)
            self.refresh()
        self.root.after(120, self.tick)

    def refresh(self):
        for i, (ip, (name, color)) in enumerate(HOSTS.items()):
            head, labels = self.labels[i]
            status = self.rows[-1][1][i][1] if self.rows else ""
            head.config(text=f"●  {name}    {ip}     {status}", fg=RED if status not in ("", "OK") else color)
            for widget, value in zip(labels, self.stats[i].values()):
                widget.config(text=value)
        self.draw()

    def draw(self, event=None):
        g = self.canvas
        g.delete("all")
        w, h = g.winfo_width(), g.winfo_height()
        if w < 100 or h < 60:
            return
        rows = self.rows[-120:]
        peak = max((ms for _, pair in rows for ms, _ in pair if ms is not None), default=0)
        scale = max(10, math.ceil(peak / 10)*10)
        bottom = h - 24
        for k in range(5):
            y = bottom - (bottom - 14)*k/4
            g.create_line(48, y, w-16, y, fill="#30394c")
            g.create_text(39, y, text=f"{scale*k/4:g}", fill=MUTED, anchor="e")
        for i, (_, color) in enumerate(HOSTS.values()):
            prev = None
            for j, (_, pair) in enumerate(rows):
                x = w-16 - (len(rows)-1-j)*(w-64)/119
                ms = pair[i][0]
                if ms is None:
                    g.create_text(x, bottom-7-i*13, text="×", fill=color)
                    prev = None
                    continue
                y = bottom - (bottom-14)*ms/scale
                if prev:
                    g.create_line(*prev, x, y, fill=color, width=3-i*2)
                if not prev or j == len(rows)-1:
                    g.create_oval(x-3, y-3, x+3, y+3, fill=color, outline="")
                prev = (x, y)
        if not rows:
            g.create_text(w/2, h/2, text="Нажми «Старт», чтобы начать замер", fill=FG, font=("Segoe UI", 12))
        else:
            g.create_text(w-16, h-10, text=rows[-1][0][11:19], anchor="e", fill=MUTED)

    def export(self):
        if not self.rows:
            messagebox.showinfo("CSV", "Пока нет данных.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                           initialfile=time.strftime("QT_%Y%m%d_%H%M%S.csv"))
        if path:
            try:
                with open(path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f, delimiter=";")
                    writer.writerow(["time", "ip", "rtt_ms", "status"])
                    for stamp, results in self.rows:
                        for ip, (ms, status) in zip(HOSTS, results):
                            writer.writerow([stamp, ip, ms, status])
            except OSError as exc:
                messagebox.showerror("CSV", str(exc))


import sys
import json
import subprocess as sp
from pathlib import Path
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

IM = '*InterruptModeration'
PROFILE = {
    IM: ("Interrupt Moderation", "0"),
    "*EEE": ("Energy-Efficient Ethernet", "0"),
    "EnableGreenEthernet": ("Green Ethernet", "0"),
    "PowerSavingMode": ("Power Saving Mode", "0"),
    "*RSS": ("Receive Side Scaling", "1")
}

def supported(p):
    if not p or p["value"] not in ("0","1"):
        return False
    if p["key"] == IM:
        return True
    values = [str(x) for x in p.get("options") or []]
    if set(values) != {"0","1"}:
        return False
    if p["key"] in ("EnableGreenEthernet","PowerSavingMode"):
        labels = [str(x).strip().lower() for x in p.get("labels") or []]
        names = dict(zip(values,labels))
        return names.get("0") in ("disabled","отключено","выключено","откл.") and names.get("1") in ("enabled","включено","вкл.")
    return True


def plan(props):
    return {k:props[k]["value"] for k,(_,goal) in PROFILE.items()
            if supported(props.get(k)) and props[k]["value"]!=goal}


PS = r"""
$ErrorActionPreference='Stop'
$WarningPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$q=$env:QT_REQUEST | ConvertFrom-Json
function Run {
  if ($q.action -eq 'process') {return [bool](Get-Process cs2 -ErrorAction SilentlyContinue)}
  $all=@(Get-NetAdapter -Physical | Sort-Object @{Expression={$_.Status -eq 'Up'};Descending=$true})
  if ($q.action -eq 'list') {
    foreach ($a in $all) {
      [pscustomobject]@{id=[string]$a.InterfaceGuid;name=$a.Name;model=$a.InterfaceDescription;state=[string]$a.Status}
    }
    return
  }
  $cards=@($all | Where-Object {([string]$_.InterfaceGuid) -eq $q.id})
  if ($cards.Count -ne 1) {throw 'Adapter unavailable'}
  $a=$cards[0]
  $name=[WildcardPattern]::Escape($a.Name)
  if ($q.action -eq 'diag') {
    $s=Get-NetAdapterStatistics -Name $name
    $cpu=@(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor | Sort-Object Name |
      Select-Object Name,PercentProcessorTime,PercentDPCTime,PercentInterruptTime)
    return [pscustomobject]@{driver=$a.DriverVersion;mac=$a.MacAddress;speed=[string]$a.LinkSpeed;
      rx=$s.ReceivedBytes;tx=$s.SentBytes;re=$s.ReceivedPacketErrors;te=$s.OutboundPacketErrors;
      rd=$s.ReceivedDiscardedPackets;td=$s.OutboundDiscardedPackets;cpu=$cpu;state=[string]$a.Status}
  }
  $props=@(Get-NetAdapterAdvancedProperty -Name $name -AllProperties | Where-Object {
      $_.Name -eq $a.Name -and $_.RegistryKeyword -and ($_.DisplayName -or $_.RegistryKeyword -eq '*InterruptModeration')
  })
  if ($q.action -eq 'read') {
    foreach ($p in $props) {
      [pscustomobject]@{key=$p.RegistryKeyword;label=$p.DisplayName;text=$p.DisplayValue;
        value=($p.RegistryValue -join ',');options=@($p.ValidRegistryValues);
        labels=@($p.ValidDisplayValues);min=$p.NumericParameterMinValue;max=$p.NumericParameterMaxValue;
        step=$p.NumericParameterStepValue}
    }
    return
  }
  if ($q.action -eq 'profile') {
    $items=@($q.changes)
    $map=@{}
    foreach ($item in $items) {
      $key=[string]$item.key
      if ($key -notin @('*InterruptModeration','*EEE','EnableGreenEthernet','PowerSavingMode','*RSS') -or
          $item.old -notin @('0','1') -or $item.new -notin @('0','1')) {throw 'Invalid profile'}
      $hits=@($props | Where-Object {$_.RegistryKeyword -eq $key})
      if ($hits.Count -ne 1 -or ($hits[0].RegistryValue -join ',') -ne $item.old) {throw "Refresh required: $key"}
      if ($key -ne '*InterruptModeration' -and @($hits[0].ValidRegistryValues) -notcontains $item.new) {throw "Invalid value: $key"}
      $map[$key]=$hits[0]
    }
    function CheckValues($field) {
      for ($i=0;$i -lt 8;$i++) {
        Start-Sleep -Seconds 1
        $fresh=@(Get-NetAdapterAdvancedProperty -Name $name -AllProperties -ErrorAction SilentlyContinue)
        $ok=$true
        foreach ($t in $items) {
          $match=@($fresh | Where-Object {$_.RegistryKeyword -eq $t.key})
          if ($match.Count -ne 1 -or ($match[0].RegistryValue -join ',') -ne $t.$field) {$ok=$false}
        }
        if ($ok) {return}
      }
      throw 'Verification failed'
    }
    $touched=@()
    try {
      foreach ($item in $items) {
        $touched+=$item
        Set-NetAdapterAdvancedProperty -InputObject $map[$item.key] -RegistryValue $item.new -NoRestart -Confirm:$false
      }
      Restart-NetAdapter -InputObject $a -Confirm:$false
      CheckValues 'new'
    } catch {
      $why=$_.Exception.Message
      foreach ($item in $touched) {
        try {Set-NetAdapterAdvancedProperty -InputObject $map[$item.key] -RegistryValue $item.old -NoRestart -Confirm:$false} catch {}
      }
      Restart-NetAdapter -InputObject $a -Confirm:$false
      CheckValues 'old'
      throw "Rolled back: $why"
    }
    return 'OK'
  }
  if ($q.action -ne 'write') {throw 'Invalid request'}
  $hits=@($props | Where-Object {$_.RegistryKeyword -eq $q.key})
  if ($hits.Count -ne 1) {throw 'Property unavailable'}
  $p=$hits[0]
  if (($p.RegistryValue -join ',') -ne $q.old) {throw 'Setting changed. Refresh first.'}
  $v=[string]$q.new
  $valid=@($p.ValidRegistryValues) -contains $v
  if ($q.key -eq '*InterruptModeration') {$valid=($v -in @('0','1'))}
  if (($q.key -in @('*ReceiveBuffers','*TransmitBuffers')) -and ($v -match '^[0-9]+$') -and
      ($null -ne $p.NumericParameterMinValue) -and ($null -ne $p.NumericParameterMaxValue)) {
    $min=[long]$p.NumericParameterMinValue
    $step=[math]::Max([long]1,[long]$p.NumericParameterStepValue)
    $valid=([long]$v -ge $min -and [long]$v -le [long]$p.NumericParameterMaxValue -and (([long]$v-$min)%$step) -eq 0)
  }
  if (!$valid -or !$v) {throw 'Unsupported value'}
  $p | Set-NetAdapterAdvancedProperty -RegistryValue $v -Confirm:$false
  for ($i=0;$i -lt 6;$i++) {
    Start-Sleep -Seconds 1
    $check=Get-NetAdapterAdvancedProperty -Name $name -AllProperties -ErrorAction SilentlyContinue |
      Where-Object {$_.RegistryKeyword -eq $q.key}
    if ($check -and ($check.RegistryValue -join ',') -eq $v) {return 'OK'}
  }
  throw 'Cannot verify. Refresh settings.'
}
try { $r=@(Run); ConvertTo-Json -InputObject $r -Depth 6 -Compress }
catch { [Console]::Out.WriteLine($_.Exception.Message); exit 1 }
"""


def system_file(name):
    return str(Path(os.environ["SystemRoot"]) / "System32" / name)


def cs2_running():
    # Toolhelp avoids spawning a PowerShell process every few seconds.
    from ctypes import wintypes as w
    class Process(c.Structure):
        _fields_ = [(name, w.DWORD) for name in ("size","usage","pid")] + [
            ("heap",c.c_size_t), ("module",w.DWORD), ("threads",w.DWORD),
            ("parent",w.DWORD), ("priority",w.LONG), ("flags",w.DWORD),
            ("name",w.WCHAR*260)]
    api=c.WinDLL("kernel32",use_last_error=True)
    snap=api.CreateToolhelp32Snapshot
    snap.argtypes=[w.DWORD,w.DWORD]
    snap.restype=w.HANDLE
    handle=snap(2,0)
    if handle==c.c_void_p(-1).value:raise c.WinError(c.get_last_error())
    try:
        entry=Process()
        entry.size=c.sizeof(entry)
        first,nxt=api.Process32FirstW,api.Process32NextW
        first.argtypes=nxt.argtypes=[w.HANDLE,c.POINTER(Process)]
        ok=first(handle,c.byref(entry))
        while ok:
            if entry.name.lower()=="cs2.exe":return True
            ok=nxt(handle,c.byref(entry))
        if c.get_last_error()!=18:raise c.WinError(c.get_last_error())
        return False
    finally:
        api.CloseHandle.argtypes=[w.HANDLE]
        api.CloseHandle(handle)


def ps(action, uid="", **args):
    env = dict(os.environ, QT_REQUEST=json.dumps(dict(action=action, id=uid, **args)))
    proc = sp.run([system_file(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile",
                   "-NonInteractive", "-Command", PS], env=env, capture_output=True,
                  encoding="utf-8", errors="replace", timeout=50, creationflags=0x08000000)
    if proc.returncode:
        raise RuntimeError(proc.stdout.strip() or proc.stderr.strip())
    return json.loads(proc.stdout)


def options(p):
    if p["key"] == IM:
        return {"Выключено":"0", "Включено":"1"}
    result = {}
    for i, val in enumerate(p["options"] or []):
        if val is not None:
            names = p["labels"] or []
            label = names[i] if i < len(names) else ""
            result[f"{label or ''}  [{val}]"] = str(val)
    return result


def numeric(p):
    return p["key"] in ("*ReceiveBuffers","*TransmitBuffers") and p["min"] is not None and p["max"] is not None


def output(parent):
    box = ScrolledText(parent, bg=PANEL, fg=FG, font=("Consolas", 11), relief="flat",
                       padx=12, pady=10, state="disabled", height=7)
    box.pack(fill="both", expand=True, padx=15, pady=9)
    return box


def show(box, value, clear=True):
    box.config(state="normal")
    if clear:
        box.delete("1.0","end")
    box.insert("end", value)
    box.see("1.0" if clear else "end")
    box.config(state="disabled")


def line(parent):
    f=tk.Frame(parent,bg=BG)
    f.pack(fill="x",padx=15,pady=6)
    return f


def button(parent, name, cmd):
    b=tk.Button(parent,text=name,command=cmd,bg="#29364c",fg=FG,activebackground="#28625d",
                activeforeground=FG,relief="flat",font=("Segoe UI",10),padx=11,pady=5,cursor="hand2")
    b.pack(side="left",padx=3)
    return b


def note(parent,text,color=MUTED,size=10):
    w=tk.Label(parent,text=text,fg=color,bg=BG,font=("Segoe UI",size),justify="left",anchor="w")
    w.pack(fill="x",padx=18,pady=5)
    return w


class Suite:
    def __init__(self,root,folder):
        self.root,self.folder=root,folder
        self.uid=""
        self.pending=False
        self.writing=False
        self.tasks=queue.Queue()
        self.props={}
        self.last=None
        self.tracer=None
        self.diag_busy=False
        self.diag_live=False
        self.auto_busy=False
        self.auto_owner=False
        self.playing=None
        root.title("Quiet_Troll   /   Network Optimizer 2.1")
        root.geometry("1080x735")
        root.minsize(920,650)
        root.config(bg=BG)
        root.protocol("WM_DELETE_WINDOW",self.close)
        style=ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook",background=BG,borderwidth=0)
        style.configure("TNotebook.Tab",background=PANEL,foreground=MUTED,padding=(14,9))
        style.map("TNotebook.Tab",background=[("selected","#245752")],foreground=[("selected","white")])
        style.configure("Treeview",fieldbackground=PANEL,background=PANEL,foreground=FG,rowheight=26)
        header=line(root)
        tk.Label(header,text="QUIET_TROLL   /   2.1",font=("Segoe UI",14,"bold"),bg=BG,fg="#52e0cc").pack(side="left")
        self.combo=ttk.Combobox(header,state="readonly",width=58)
        self.combo.pack(side="left",padx=13,expand=True,fill="x")
        self.combo.bind("<<ComboboxSelected>>",lambda e:self.pick())
        button(header,"Обновить",self.scan)
        self.status=note(root,"Загрузка…")
        self.tabs=ttk.Notebook(root)
        self.tabs.pack(expand=True,fill="both",padx=8,pady=5)
        pages=[]
        for title in ("Тест сети","Адаптер","Маршрут","Gaming Mode","Диагностика","Журнал"):
            f=tk.Frame(self.tabs,bg=BG)
            self.tabs.add(f,text=title)
            pages.append(f)
        test,adapter,route,game,diag,log=pages
        self.monitor=Monitor(test)
        note(adapter,"Выбери параметр. Доступные значения сообщает драйвер. Перед первым изменением сохраняется исходное значение.")
        bar=line(adapter)
        self.choice=ttk.Combobox(bar,state="readonly",width=30)
        self.choice.pack(side="left",padx=5)
        button(bar,"Применить",self.apply)
        button(bar,"Вернуть исходное",self.restore)
        self.hint=note(adapter,"")
        holder=line(adapter)
        holder.pack_configure(expand=True,fill="both")
        self.tree=ttk.Treeview(holder,columns=("name","val","key","saved"),show="headings",selectmode="browse")
        for key,title,width in zip(self.tree["columns"],("Параметр","Сейчас","Ключ драйвера","Копия"),(305,195,245,80)):
            self.tree.heading(key,text=title)
            self.tree.column(key,width=width)
        scroll=ttk.Scrollbar(holder,command=self.tree.yview)
        scroll.pack(side="right",fill="y")
        self.tree.config(yscrollcommand=scroll.set)
        self.tree.pack(fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",lambda e:self.selected())
        bar=line(route)
        for ip in HOSTS:
            button(bar,"Трассировка  "+ip,lambda ip=ip:self.trace(ip))
        button(bar,"Стоп",self.cancel_trace)
        note(route,"До 30 переходов. Звёздочка означает отсутствие ответа узла на пробу. Дальше маршрут может работать.")
        self.route=output(route)
        self.data={"original":{}}
        self.game_status=note(game,"Загрузка…","#52e0cc",15)
        self.grid=ttk.Treeview(game,columns=("name","now","target","before"),show="headings",height=5)
        for key,label in zip(self.grid["columns"],("Параметр","Сейчас","Цель профиля","До включения")):
            self.grid.heading(key,text=label)
            self.grid.column(key,width=270 if key=="name" else 140)
        self.grid.pack(fill="x",padx=18,pady=6)
        self.switch=button(line(game),"Включить",lambda:self.gaming("game" not in self.data))
        self.switch.config(state="disabled")
        self.auto=tk.BooleanVar()
        tk.Checkbutton(game,text="Следить за cs2.exe в этом сеансе",variable=self.auto,command=self.watch_change,
                       bg=BG,fg=FG,selectcolor=PANEL,activebackground=BG,activeforeground=FG).pack(anchor="w",padx=15,pady=10)
        note(game,"Автоматизация действует со следующего запуска CS2. Изменения кратковременно прерывают связь.\nЗакрытие утилиты оставляет профиль на карте. Для отката нажми «Выключить и восстановить».","#ffae63")
        self.watch_status=note(game,"")
        bar=line(diag)
        button(bar,"Снять показатели",self.diagnostics)
        button(bar,"Обновлять / пауза",self.live)
        button(bar,"Запомнить фон",lambda:self.compare(True))
        button(bar,"Сравнить под нагрузкой",lambda:self.compare(False))
        self.baseline=None
        self.compare_label=note(diag,"Для сравнения запусти тест сети. После 30 проб запомни фон, затем создай нагрузку и дождись ещё 30 проб.")
        self.diag=output(diag)
        self.logbox=output(log)
        note(log,"Локальные копии и журнал: "+str(folder))
        self.log("Тесты используют маршрут Windows. Выбор карты относится к настройкам и диагностике.")
        self.scan()
        self.poll()
        self.watch()

    def log(self,msg):
        row=time.strftime("%H:%M:%S")+"   "+msg+"\n"
        self.status.config(text=msg.splitlines()[0][:114])
        show(self.logbox,row,False)
        try:
            with (self.folder/"events.log").open("a",encoding="utf-8") as f:
                f.write(datetime.now().date().isoformat()+" "+row)
        except OSError:
            self.status.config(text="Журнал доступен только в окне приложения")

    def job(self,func,done,fail=None):
        def run():
            try:
                result=func()
            except Exception as exc:
                self.tasks.put((fail or self.error,str(exc)))
            else:
                self.tasks.put((done,result))
        threading.Thread(target=run,daemon=True).start()

    def error(self,msg):
        self.log("Ошибка: "+msg)
        messagebox.showerror("Quiet_Troll",msg[:900])

    def poll(self):
        self.root.after(120,self.poll)
        while not self.tasks.empty():
            func,arg=self.tasks.get_nowait()
            func(arg)

    def lock(self,value):
        self.pending=value
        self.switch.config(state="disabled" if value or self.auto.get() or not (plan(self.props) or "game" in self.data) else "normal")
        self.combo.config(state="disabled" if value or self.auto.get() else "readonly")

    def scan(self):
        if self.pending or self.auto.get():return
        self.lock(True)
        self.log("Поиск физических адаптеров…")
        def found(cards):
            self.cards=cards
            self.combo.set("")
            self.combo["values"]=[f"{a['name']}  ·  {a['model']}  ({a['state']})" for a in cards]
            if not cards:
                self.uid=""
                self.loaded([])
                return self.error("Физические адаптеры не найдены")
            self.combo.current(next((i for i,a in enumerate(cards) if a["id"]==self.uid),0))
            self.pick()
        self.job(lambda:ps("list"),found,self.read_error)

    def pick(self):
        self.uid=self.cards[self.combo.current()]["id"]
        self.last=None
        show(self.diag,"Выбери «Снять показатели» для проверки карты.")
        self.reload()

    def read_error(self,msg):
        self.loaded([])
        self.error(msg)

    def reload(self):
        self.lock(True)
        self.job(lambda:ps("read",self.uid),self.loaded,self.read_error)

    def path(self):
        import uuid
        return self.folder/(str(uuid.UUID(self.uid.strip("{}")))+".json")

    def save(self,data):
        path=self.path()
        temp=path.with_suffix(".tmp")
        temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        temp.replace(path)
        self.data=data

    def loaded(self,rows):
        self.lock(False)
        self.props={}
        self.tree.delete(*self.tree.get_children())
        self.choice.set("")
        self.hint.config(text="")
        self.game_status.config(text="Параметр недоступен")
        self.data={"original":{}}
        try:
            if self.uid and self.path().exists():
                self.data=json.loads(self.path().read_text(encoding="utf-8"))
                if not isinstance(self.data["original"],dict):raise ValueError("Некорректная копия")
        except Exception as exc:
            self.lock(True)
            return self.error(str(exc))
        for p in rows:
            key=p["key"]
            if key in self.props:continue
            self.props[key]=p
            self.tree.insert("","end",iid=key,values=(p["label"] or key,p["text"] or p["value"],key,self.data["original"].get(key,"—")))
        if isinstance(self.data.get("game"),str):
            self.data["game"]={IM:self.data["game"]}
        self.profile_view()
        self.log(f"Параметров: {len(self.props)}. Цели теста: 1.1.1.1 и 8.8.8.8. Трафик идёт по маршруту Windows.")

    def current(self):
        sel=self.tree.selection()
        return self.props.get(sel[0]) if sel and not self.pending else None

    def selected(self):
        p=self.current()
        if not p:return
        opts=options(p)
        self.choice.config(values=list(opts),state="normal" if numeric(p) else "readonly")
        self.choice.set(next((k for k,v in opts.items() if v==p["value"]),p["value"]))
        info="Только просмотр"
        if opts:info="Выбери значение из списка"
        if numeric(p):info=f"Диапазон {p['min']} – {p['max']}, шаг {p['step'] or 1}"
        self.hint.config(text=info)

    def apply(self):
        p=self.current()
        if not p:return
        val=self.choice.get()
        v=options(p).get(val,val if numeric(p) and val.isdecimal() else None)
        if v is None:return self.log("Выбери допустимое значение драйвера.")
        if numeric(p) and (not v.isdecimal() or not int(p["min"]) <= int(v) <= int(p["max"]) or (int(v)-int(p["min"])) % max(1,int(p["step"] or 1))):
            return self.log("Значение вне диапазона или не соответствует шагу.")
        self.change(p,v)

    def restore(self):
        p=self.current()
        if not p:return
        if p["key"] in self.data["original"]:self.change(p,self.data["original"][p["key"]])
        else:self.log("Для этого параметра нет копии.")

    def profile_view(self):
        saved=self.data.get("game",{})
        self.grid.delete(*self.grid.get_children())
        def label(v):
            return {"1":"Enabled","0":"Disabled"}.get(v,"—")
        for key,(title,goal) in PROFILE.items():
            p=self.props.get(key)
            self.grid.insert("","end",values=(title,label(p["value"]) if p else "—",
                label(goal) if supported(p) else "Пропуск",label(saved.get(key))))
        if saved:
            active=all(self.props.get(k,{}).get("value")==PROFILE[k][1] for k in saved if k in PROFILE)
            msg="●   Gaming Mode   ON" if active else "●   Проверь восстановление профиля"
        else:
            count=len(plan(self.props))
            msg=f"Gaming Mode   OFF     /     Изменений при включении: {count}"
        self.game_status.config(text=msg,fg="#52e0cc" if saved and active else "#ffae63")
        self.switch.config(text="Выключить и восстановить" if saved else "Включить Gaming Mode",
                           bg="#953849" if saved else "#176958")
        self.lock(False)

    def gaming(self,on,auto=False):
        if self.pending or (self.auto.get() and not auto):return
        if on and "game" in self.data:return
        saved=plan(self.props) if on else self.data.get("game",{})
        if not saved:return self.log("Нет параметров для изменения.")
        changes=[]
        for key,old in saved.items():
            p=self.props.get(key)
            if key not in PROFILE or not supported(p) or old not in ("0","1"):
                self.auto.set(False)
                self.lock(False)
                return self.error("Проверь доступность параметра "+key+". Копия сохранена.")
            target=PROFILE[key][1] if on else old
            if p["value"]!=target:
                changes.append(dict(key=key,old=p["value"],new=target))
        lines=[PROFILE[x["key"]][0]+": "+x["old"]+" → "+x["new"] for x in changes]
        if changes and not auto and not messagebox.askyesno("Gaming Mode",
            self.combo.get()+"\n\n"+"\n".join(lines)+"\n\n0 — Disabled, 1 — Enabled. Связь прервётся. Применить?"):return
        if on:
            data=dict(self.data,game=saved,original=dict(self.data["original"]))
            for k,v in saved.items():data["original"].setdefault(k,v)
            try:self.save(data)
            except OSError as exc:return self.error(str(exc))
        uid=self.uid
        self.writing=True
        self.lock(True)
        self.log("Проверка профиля. "+"  ".join(lines))
        def fail(msg):
            self.writing=False
            self.auto.set(False)
            self.reload()
            self.error(msg+"\nКопия сохранена. Проверь карту и при необходимости нажми «Выключить и восстановить».")
        def done(_):
            self.writing=False
            if not on:
                data=self.data.copy()
                data.pop("game",None)
                try:self.save(data)
                except OSError as exc:return fail(str(exc))
            self.auto_owner=auto and on
            self.log("Игровой профиль применён." if on else "Исходные значения восстановлены.")
            self.reload()
        if changes:self.job(lambda:ps("profile",uid,changes=changes),done,fail)
        else:done(None)

    def change(self,p,v):
        key=p["key"]
        old=p["value"]
        if key in PROFILE and ("game" in self.data or self.auto.get()):
            return self.log("Сначала отключи автоматизацию и игровой профиль.")
        if old==v:
            return self.log("Значение уже установлено.")
        if not old or (old not in options(p).values() and not numeric(p)):
            return self.log("Нет проверенного значения для отката. Изменение пропущено.")
        if not messagebox.askyesno("Перезапуск адаптера",
            f"{self.combo.get()}\n{key}: {old} → {v}\n\nСвязь временно прервётся. Применить?"):return
        d=dict(self.data,original=dict(self.data["original"]))
        d["original"].setdefault(key,old)
        try:self.save(d)
        except OSError as exc:return self.error(str(exc))
        self.writing=True
        self.lock(True)
        self.log(f"{key}: {old} → {v}. Ожидание проверки…")
        uid=self.uid
        def finish(err=None):
            self.writing=False
            if not err:
                self.log(f"{key}: {v}. Проверено.")
            self.reload()
            if err:
                self.auto.set(False)
                self.error(err+"\nОбнови настройки и проверь состояние карты.")
        self.job(lambda:ps("write",uid,key=key,old=old,new=v),lambda _:finish(),finish)

    def watch_change(self):
        if self.pending:
            self.auto.set(not self.auto.get())
            return self.log("Дождись завершения текущей операции.")
        if self.auto.get():
            if self.pending or "game" in self.data or not plan(self.props):
                self.auto.set(False)
                return self.log("Нет доступных изменений или профиль уже сохранён.")
            if not messagebox.askyesno("Автоматический режим","При запуске и выходе из CS2 связь прервётся. Включить слежение?"):
                self.auto.set(False)
                return
        self.playing=None
        self.lock(self.pending)
        self.watch_status.config(text="Ожидание CS2…" if self.auto.get() else "Слежение отключено")
        if not self.auto.get() and self.auto_owner and not self.pending:self.gaming(False)

    def watch(self):
        self.root.after(3500,self.watch)
        if self.auto_busy or self.pending:return
        self.auto_busy=True
        def state(r):
            self.auto_busy=False
            if self.pending:return
            now=r[0]
            prev=self.playing
            self.playing=now
            self.watch_status.config(text="CS2 запущена" if now else "CS2 не запущена")
            if not self.auto.get():return
            if prev is False and now:self.gaming(True,True)
            if prev and not now and self.auto_owner:self.gaming(False,True)
        def fail(msg):
            self.auto_busy=False
            self.watch_status.config(text="Статус CS2 недоступен")
            if self.auto.get():
                self.auto.set(False)
                self.lock(self.pending)
                self.error(msg)
        self.job(lambda:[cs2_running()],state,fail)

    def trace(self,ip):
        if self.tracer is not None:return self.log("Сначала останови текущую трассировку.")
        try:
            proc=sp.Popen([system_file("tracert.exe"),"-d","-4","-h","30","-w","800",ip],
                          stdout=sp.PIPE,stderr=sp.STDOUT,creationflags=0x08000000)
        except OSError as exc:return self.error(str(exc))
        self.tracer=proc
        show(self.route,"→ "+ip+"\n")
        def stream():
            for data in proc.stdout:
                self.tasks.put((lambda t:show(self.route,t,False) if self.tracer is proc else None,
                                data.decode("oem",errors="replace").replace("\r","")))
            return proc.wait()
        def end(code):
            if self.tracer is proc:
                self.tracer=None
                self.log(f"Трассировка {ip} завершена. Код {code}")
        self.job(stream,end,end)

    def cancel_trace(self):
        if self.tracer:
            self.tracer.terminate()
            self.tracer=None
            show(self.route,"\nОстановлено.\n",False)

    def live(self):
        self.diag_live=not self.diag_live
        self.log("Автообновление диагностики "+("включено" if self.diag_live else "приостановлено"))
        if self.diag_live:self.diagnostics()

    def diagnostics(self):
        if self.diag_busy:return
        if not self.uid:
            self.diag_live=False
            return self.log("Выбери адаптер.")
        self.diag_busy=True
        uid=self.uid
        def finish(r):
            self.diag_busy=False
            if self.diag_live:self.root.after(2200,lambda:self.diagnostics() if self.diag_live else None)
            if uid!=self.uid:return
            d=r[0]
            if d.get("rx") is None or d.get("tx") is None:
                show(self.diag,"Драйвер не вернул счётчики трафика.")
                return
            now=time.monotonic()
            speed="Скорость трафика появится после второго замера."
            if self.last:
                t,rx,tx=self.last
                if d["rx"]>=rx and d["tx"]>=tx:
                    speed="Приём %.2f Мбит/с      Передача %.2f Мбит/с"%(
                        (d["rx"]-rx)*8e-6/(now-t),(d["tx"]-tx)*8e-6/(now-t))
            self.last=(now,d["rx"],d["tx"])
            text=(f"{time.strftime('%H:%M:%S')}   {d['state']}   {d['speed']}    MAC {d['mac']}    Драйвер {d['driver']}\n"
                  f"{speed}\n\nОшибки RX / TX: {d['re']} / {d['te']}      Отброшено RX / TX: {d['rd']} / {d['td']}\n"
                  "Счётчики накопительные. DPC и ISR показывают долю времени CPU, не задержку.\n\n"
                  "Логический CPU       Загрузка       DPC       ISR\n")
            for row in d["cpu"]:
                row={k:"—" if v is None else v for k,v in row.items()}
                text+=f"{row['Name']:<18}{row['PercentProcessorTime']:>9}%{row['PercentDPCTime']:>10}%{row['PercentInterruptTime']:>9}%\n"
            show(self.diag,text)
        def fail(msg):
            self.diag_busy=self.diag_live=False
            show(self.diag,msg)
        self.job(lambda:ps("diag",uid),finish,fail)

    def compare(self,base):
        rows=self.monitor.rows
        if len(rows)<30:return self.log("Сначала собери 30 замеров в разделе «Тест сети».")
        stats=[Stats(),Stats()]
        for _,pair in rows[-30:]:
            for s,(ms,_) in zip(stats,pair):s.add(ms)
        if base:
            self.baseline=(rows[-1][0],stats)
            return self.compare_label.config(text="Фон сохранён. Создай нагрузку на канал, собери 30 новых проб и нажми «Сравнить под нагрузкой».")
        if not self.baseline or rows[-30][0]<=self.baseline[0]:
            return self.log("Нужны сохранённый фон и 30 новых замеров.")
        result=[]
        for ip,a,b in zip(HOSTS,self.baseline[1],stats):
            delta=f"{b.total/b.ok-a.total/a.ok:+.1f} мс" if a.ok and b.ok else "нет ответов"
            result.append(f"{ip}     Изменение среднего RTT {delta}     P95 {a.values()[6]} → {b.values()[6]} мс     Потери {a.values()[5]} → {b.values()[5]}")
        self.compare_label.config(text="\n".join(result))

    def close(self):
        if self.writing:return self.log("Дождись завершения изменения.")
        if "game" in getattr(self,"data",{}) and not messagebox.askyesno("Gaming Mode",
            "Закрыть и оставить профиль активным? Для восстановления выбери «Нет», затем выключи Gaming Mode."):return
        self.cancel_trace()
        if self.monitor.stop:self.monitor.stop.set()
        self.root.destroy()


def start():
    root=tk.Tk()
    root.withdraw()
    if os.name!="nt":
        return messagebox.showinfo("Quiet_Troll","Нужна Windows 10 или 11.")
    if not c.windll.shell32.IsUserAnAdmin():
        params=sp.list2cmdline([str(Path(__file__).resolve())])
        if c.windll.shell32.ShellExecuteW(None,"runas",sys.executable,params,None,1)<=32:
            messagebox.showwarning("Quiet_Troll","Запрос прав администратора отменён или не выполнен.")
        return
    mutex=c.windll.kernel32.CreateMutexW
    mutex.restype=c.c_void_p
    mutex.argtypes=[c.c_void_p,c.c_int,c.c_wchar_p]
    handle=mutex(None,False,"Local\\QuietTrollOptimizer2")
    if not handle or c.windll.kernel32.GetLastError()==183:
        return messagebox.showinfo("Quiet_Troll","Проверь, не открыта ли уже программа.")
    folder=Path(os.environ["LOCALAPPDATA"])/"QuietTrollOptimizer"
    try:
        folder.mkdir(exist_ok=True)
        Suite(root,folder)
    except Exception as exc:
        return messagebox.showerror("Ошибка запуска",str(exc))
    root.deiconify()
    root.mainloop()


if __name__=="__main__":
    start()
