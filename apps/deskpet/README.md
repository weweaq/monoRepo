# deskpet — Windows 桌面宠物

读取本机 DyberPet 角色包，在桌面右下角显示一个置顶透明的像素角色：能拖动、会掉落、点击有反应，按「旁边是谁」切换动作与台词，没人时睡觉、有人回来时唤醒打招呼。

- 只做展示与交互，**不产生事实、不写数据库、不调用 LLM**
- 身份识别交给独立的 sidecar 进程：本仓的 `face_observe` 抓帧后调用 `GenericAgent/face_console` 的 `/api/recognize`，再归一成 `/observe`
- 角色美术资源不进仓，需自备 DyberPet 角色包

技术细节见 [docs/deskpet-tech.md](docs/deskpet-tech.md)，架构图见 [docs/architecture-flow.mmd](docs/architecture-flow.mmd)，执行记录见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 快速开始

```powershell
# 1. 安装成员依赖（首次）
uv sync --all-packages

# 2. 准备本机配置（两个文件都 gitignored，可自由改）
Copy-Item apps/deskpet/config/deskpet.example.json apps/deskpet/config/deskpet.json
Copy-Item apps/deskpet/config/reactions.example.json apps/deskpet/config/reactions.json
#    然后把 deskpet.json 里的 character.pack_dir 改成自己的 DyberPet 角色包目录

# 3. 启动
uv run --package deskpet deskpet
#    或指定配置：uv run --package deskpet deskpet --config <path>
```

退出：系统托盘图标右键 → 退出；或结束 `pythonw` 进程。

## 角色包格式

兼容 DyberPet 的 `res/role/<name>` 目录：

```
<pack_dir>/
├── pet_conf.json      # width / height / scale / random_act
├── act_conf.json      # 动作名 → { images, act_num, frame_refresh }
└── action/
    ├── stand_0.png ... stand_4.png
    ├── angry_0.png
    └── ...
```

要点：`act_num` 是**播放次数**不是帧数；帧按数字后缀整数排序；必须有 `default` 动作。

## 反应配置

`reactions.json` 按身份 key 配置动作与台词：

```json
{
  "identities": {
    "me": { "display_name": "主人", "greet_action": "default", "switch_action": "angry",
            "click_action": "angry", "greet_lines": ["你回来了"], "switch_lines": ["又见面了"],
            "click_lines": ["别戳我"], "music": "bgm/me.mp3" },
    "unknown": { "display_name": "客人", "click_action": "angry",
                 "greet_lines": ["你好呀"], "click_lines": ["别戳我", "哎呀"] }
  },
  "fallback_identity": "unknown"
}
```

动作名不存在时回落 `default`；`switch_lines` 为空时回落 `greet_lines`。

`music` 为该身份被认出（唤醒打招呼或换人）时播放的音频，相对路径以 `reactions.json` 所在目录为基准，也支持绝对路径。文件不存在时只告警、不播放。播放由 `music.py` 通过 Windows 自带 MCI 完成，支持 mp3/wav 等格式，无需额外依赖；全局开关与音量在 `deskpet.json` 的 `music` 段配置：

```json
"music": { "enabled": true, "volume": 60, "stop_on_absent": true }
```

`stop_on_absent` 为 `true` 时，无人满 `absent_after_seconds` 进入沉睡会同时停止音乐；换人时自动切到新身份的音乐，新身份没配 `music` 时会停掉上一位的音乐。

## 识别 sidecar（face_observe）

`src/deskpet/sidecar/face_observe.py` 是独立进程：抓摄像头帧 → POST 给 `face_console` 的 `/api/recognize` → 取最大人脸 → 按 `identity_map` 归一 → 在 `127.0.0.1:8124` 暴露 `/observe`。

前置条件：`GenericAgent/face_console` 已在 `127.0.0.1:7861` 运行，且人脸库里已登记你的照片。

```powershell
# 1. 本机配置（gitignored）
Copy-Item apps/deskpet/config/sidecar.example.json apps/deskpet/config/sidecar.json
#    把 identity_map 改成 {"<face_console 里的名字>": "me"}

# 2. 用带 cv2 的解释器启动（本机为 base conda）
D:\softwares\miniconda\python.exe apps\deskpet\src\deskpet\sidecar\face_observe.py --config apps\deskpet\config\sidecar.json

# 3. 验证
Invoke-RestMethod http://127.0.0.1:8124/health
Invoke-RestMethod http://127.0.0.1:8124/observe
```

然后把 `deskpet.json` 的 `perception.kind` 改成 `http`。摄像头同一时刻只能被一个进程占用：日常只跑 sidecar，需要登记/管理人脸时再开 face_console 网页。

`/observe` 返回：

```json
{"present": true, "identity": "me", "confidence": 0.67, "ts_ms": 1710000000000, "faces": 1}
```

deskpet 只消费这个结果，不做识脸。sidecar 或 face_console 不可达时 `/observe` 返回 503，桌宠保持原状态继续运行。

识别 polling 偶发漏检（单帧无人）时，sidecar 在 `presence_hold_seconds`（默认 3.0s）窗口内沿用最近一次「有人」的结果，避免桌宠被逐帧闪断；超过窗口或从未检测到有人则回落为无人。该值在 `sidecar.json` 里可调。

## 测试

```powershell
uv run --package deskpet pytest apps/deskpet/tests
uv run ruff check apps/deskpet
```

## 已知限制

- 全屏独占游戏下置顶失效（不支持该场景）
- 高 DPI 定位按主屏探针实测倍率，多显示器不同缩放比需另行复测
- 识别依赖 `face_console` 与本机摄像头；镜头被遮挡/关闭时 sidecar 只能拿到黑帧，桌宠会一直判定无人
- 摄像头独占：sidecar 运行期间，face_console 网页打不开摄像头
