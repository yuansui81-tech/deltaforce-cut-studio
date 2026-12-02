# 三角洲行动高光剪辑

把《三角洲行动》录像剪成一条带配乐、特效和转场的高光，同时输出 **MP4、发布封面和可编辑的剪映草稿**。输入可以是 OBS、NVIDIA 即时回放或 WeGame「洲洲时刻」导出的录像。可在 Windows 上自动挑选交战、按自己的时间码直接剪，也可以交给 Codex 或 DSH，由 Agent 核对镜头并编排成片。

## 在 Windows 上剪出第一条视频

1. 准备 **Windows x64、64 位 Python 3.12** 和一段游戏录像。3.12 支持自动识别中文横幅和手动选段。使用剪映专业版查看和编辑草稿。工具会随依赖安装 FFmpeg。[下载 Windows 版 Python](https://www.python.org/downloads/windows/)
2. 在本仓库打开 **Releases → 最新版 → Assets**，下载并解压 `dsh-deltaforce-cut-1.7.0-windows.zip`（后续版本选择对应的 `windows.zip`）。也可以用 **Code → Download ZIP** 获取源码。进入包含 `setup.ps1` 的目录，打开 PowerShell，执行一次安装命令：

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
   ```

   安装程序在工具目录创建独立的 `.venv`。如果 Python 安装在自选位置，可以给上面的命令追加 `-Python 'D:\Python312\python.exe'`。

3. **把一段录像直接拖到 `delta-cut.cmd` 上即可自动剪辑。** 默认在录像所在文件夹的 `output` 中查看成片和草稿快捷方式。若要指定高燃风格或标题，可在 PowerShell 运行下面的命令，将示例路径换成自己的录像位置。

   ```powershell
   .\delta-cut.cmd quick '.\video\match.mp4' --style rush --title '破阵'
   ```

   如果已知道要剪哪几秒，直接指定原片区间。例如一段至少 6 秒的录像可这样试剪：

   ```powershell
   .\delta-cut.cmd quick '.\video\match.mp4' --clip 0:2.5 --clip 3:6 --style rush --name '我的第一条高光_v1'
   ```

上述 PowerShell 命令会把成片、JPG 封面、分镜 JSON 和草稿目录快捷方式写入当前工作目录的 `output`。打开剪映专业版，在本地草稿里找与成片同名的项目。`quick` 自动为新版本取名；自行指定 `--name` 时，每次导出换一个版本名，例如 `我的第一条高光_v2`。

工具优先读取剪映的草稿保存位置，找不到时会把工程写入 `output\drafts`。可以在导出命令末尾加 `--drafts '.\drafts'` 指定位置。要让工程出现在剪映首页，请使用剪映「设置」中的草稿保存目录。草稿直接引用源录像，继续编辑时请保留录像及其路径。

## 让 Agent 从长录像里挑高光

- **Codex**：先将完整工具解压到用户技能目录中的 `dsh-deltaforce-cut` 文件夹，再在该文件夹中运行上面的安装命令。默认位置为 `%USERPROFILE%\.codex\skills\dsh-deltaforce-cut\SKILL.md`；配置了 `CODEX_HOME` 时，使用该目录下的 `skills\dsh-deltaforce-cut`。在 Codex 中打开存放录像的工作区，开一个新对话。
- **DSH**：在「插件 → 添加插件」中选择包含 `package.json` 和 `SKILL.md` 的本地工具目录，并在该目录完成 Windows 依赖安装。插件向 DSH 的 `skills` 服务注册同一套剪辑流程。

可以直接说：

> 把 video 文件夹里的三角洲录像剪成高燃版。保留我的击败和连杀，换弹时让音乐收一下，结尾用最清楚的战果。给我 MP4、封面和同版剪映草稿。

启用 Windows 简体中文 OCR 后，Agent 可用横幅识别和原声音量找到候选位置，再从画面核实击败、助攻和结算提示。在终端单独扫描的命令如下；报告会写入 `proj\render_tmp\first-match\`：

```powershell
.\.venv\Scripts\python.exe .\scripts\scan_new.py first-match '.\video\match.mp4'
```

扫描默认按 12 fps 读整幅画面。`report.txt` 和 `kills.json` 同时列出建议区间及待复核区间，包括可能漏掉击倒的助攻提示和只有枪声的镜头。直播回放中的压缩噪点容易让识别漏字，尽量使用保留 HUD 和原声的本地原录像。长片可用 `--jobs 4 --chunk 600` 并行处理。

若系统没有中文识别引擎，可在 Windows 的语言设置中安装中文 OCR，或用 `--clip` 指定区间。如果中文标题缺字，可安装 Windows 的简体中文补充字体，或将环境变量 `DELTA_CUT_FONT` 指向本机支持中文的字体文件。

## 调整剪法

要组合多个录像或精确指定重拍，可以编辑分镜文件。下面的示例截取原片的 0–2.5 秒和 3–6 秒，第二段提前 8 帧渐入。用你自己的 `in`、`out` 和 `hit_src_time` 替换示例时间，`--source` 将分镜中的 `match` 指向实际录像。[示例分镜](docs/example-plan.json)

```powershell
.\delta-cut.cmd .\docs\example-plan.json --source 'match=.\video\match.mp4' --name '我的精剪_v1' --style rush --title '破阵'
```

| 想调整什么 | 设置 |
| --- | --- |
| 音乐和节奏 | 默认 `cinematic` 生成原创配乐。`--style rush` 使用吉他配乐和高燃包装，`--music-file '歌曲.wav' --music-start 12.5` 指定本地录音及入乐位置，`--no-music` 保留游戏原声和剪辑音效。 |
| 动作卡点 | 分镜的 `in`、`out`、`hit_src_time` 都使用原片秒数。`speed` 默认 1.1，设为 1 可保持原速。`short_title` 记录内容，`chapter_title` 指定章节标题。 |
| 镜头衔接 | 在即将入场的镜头上写 `join`。`pre` 让新镜头提前渐入，`post` 让上一镜的动作延续到本镜开头再渐隐，`cut` 保留硬切。`join_frames` 指定帧数。手写了任一处 `join` 之后，其余切点按硬切处理。 |
| 现有粗剪 | `--base '粗剪.mp4'` 复用与分镜逐帧一致的纯画面和原声。 |
| 输出目录 | `--output '成片目录'` 指定成片位置，`--drafts '剪映草稿目录'` 指定草稿位置。 |

剪映草稿里的原录像、动态标题、实拍转场、游戏原声、配乐和音效可分轨调整。高燃版在合适的切点选用相邻录像的连续帧做短叠化。「实拍转场」轨可调整镜头入出点与不透明度。完整参数见 `.\delta-cut.cmd --help`。[分镜与剪辑流程](SKILL.md) · [三角洲配乐手册](docs/MUSIC.md)

## 许可与素材

本工具基于 cemcarolo 的 dsh-deltaforce-cut，代码采用 MIT 许可。[上游仓库](https://github.com/cemcarolo/dsh-deltaforce-cut)

高燃模式收录 Zane Little 以 CC0 1.0 发布的《Achilles》，包内为该录音的 Opus 转码。配乐手册中的其他曲目供选曲参考。自选录音的发布权限取决于具体音源及平台授权。[《Achilles》作者发布页](https://opengameart.org/content/achilles) · [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)
