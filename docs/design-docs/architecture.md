# IcePlayer 架构

- **状态**：✅ 已实施（执行计划 `exec-plans/active/module-refactoring.md`）
- **日期**：2026-11-25

## 1. 总览

代码分为两层，依赖只有一个方向：

```
iceplayer/
├── app.py               组装根：创建 PlayerController，再创建主窗口；单实例
├── core/                业务层 —— 不 import QtWidgets，不 import ui/
│   ├── controller.py    PlayerController：界面的唯一入口，协调下面三个服务
│   ├── library.py       SongLibrary：歌单、当前歌曲、失效标记；audio_files_in 扫描目录
│   ├── playback.py      PlaybackController：QMediaPlayer、播放/暂停淡出/进度/音量
│   ├── lyric_service.py LyricService：本地歌词、在线搜索调度、歌词栏显示文字
│   ├── lrc.py           LRC 解码/解析/读写、Lyrics 时间轴（纯 Python）
│   ├── lrclib.py        lrclib.net 搜索（纯 Python；多源歌词库在此扩展）
│   ├── update_check.py  检查 GitHub 最新发布版本（UpdateCheck 后台线程 + 信号）
│   ├── playlist.py      播放模式、下一首算法、IceList.json 存档（纯 Python）
│   └── tags.py          mutagen 读标签、旧 GBK/Shift-JIS 修复（纯 Python）
└── ui/                  界面层 —— 只做显示和事件转发
    ├── main_window.py   IcePlayer 主窗口
    ├── mini_window.py   MiniWindow 迷你窗口
    ├── about_dialog.py  AboutDialog 关于
    ├── lyric_window.py  LyricWindow 桌面歌词
    └── widgets.py       通用控件（按钮、滚动标题、进度条、音量、歌单表格）
```

**规则**（`tests/test_architecture.py` 自动检查）：

1. `core/` 不得 import `PySide6.QtWidgets` 或 `iceplayer.ui`。
2. 界面 → 业务：调用 `PlayerController` 的公开方法。
3. 业务 → 界面：只发 Qt 信号；业务层不持有、不调用任何窗口或控件。
4. 各窗口互相独立：迷你窗口、关于、歌词栏都不 import 主窗口；迷你窗口只依赖 `PlayerController`，
   需要别的窗口做的事（返回主界面、桌面歌词、退出）用信号发出，由主窗口连接。

## 2. 模块依赖图

```
                    app.py
                 ┌────┴─────────────┐
                 ▼                  ▼
        ui/main_window ──────► core/controller
         │   │   │                 │    │     │
         ▼   ▼   ▼                 ▼    ▼     ▼
   mini_window  lyric_window   library playback lyric_service
   about_dialog  widgets          │              │      │
         │                        ▼              ▼      ▼
         └──► core/controller   playlist        lrc   lrclib
              （仅迷你窗口）                       tags（由 controller 使用）
```

## 3. 数据流

### 3.1 播放一首歌（双击歌单 / 下一首 / 歌曲结束）

```
用户双击第 2 行
   │ main_window.play_index(2)
   ▼
PlayerController.play_index(2)
   ├─► library.set_current(2) ──── current_changed(2) ──► 主窗口：第 2 行加粗、滚动到可见
   ├─► playback.load(path)  ─────── playing_changed(True) ─► 主窗口/迷你窗口：显示暂停按钮
   ├─► tags.read_tags(path)   （mutagen，立即读完）
   ├─► lyric_service.load_song(path)
   │        └─ 读 song.lrc ──────── text_changed(文件名) ─► 歌词栏
   └─► song_started(2, path) ─────────────────────────────► 主窗口：标题=文件名、song.jpg/默认封面

Qt 读完元数据
   playback.metadata_changed ─► PlayerController._on_metadata
   ├─► song_info_changed(SongInfo) ───────────────────────► 主窗口：标题、歌手、专辑、内嵌封面
   └─► lyric_service.set_tags(...) ─ text_changed(标题) ──► 歌词栏（没有歌词时）

播放中
   playback.position_changed(ms) ─┬─► PlayerController.position_changed ─► 主窗口：进度条、时间
                                  └─► lyric_service.update_position(ms)
                                           └─ text_changed(当前歌词行) ─► 歌词栏

歌曲结束
   playback.ended ─► PlayerController._on_ended ─► 按播放模式 play_index(下一行) / 单曲循环重播
```

### 3.2 在线搜索歌词

```
点击歌词按钮
   main_window.toggle_lyrics()
   ├─ 显示歌词栏 ─ LyricWindow.visibility_changed(True) ─► lyric_service.set_bar_visible(True)
   └─► lyric_service.search_online()
          ├─ 已有歌词 / 有 .lrc / 已搜索过 → 不搜索（控制台说明原因）
          ├─ text_changed("正在搜索歌词…") ─► 歌词栏
          └─ LyricSearch 后台线程：lrclib.search_lrclib(歌名, 歌手, 时长)
                 └─ finished(path, lrc, error)（回到界面线程）
                        ├─ 已换歌 → 忽略
                        ├─ 找到 → lrc.save_lrc_for() 保存 song.lrc；text_changed(当前行)
                        ├─ 没找到 → text_changed("没有找到歌词")
                        └─ 失败 → text_changed("歌词搜索失败，请检查网络")，允许重试

歌词栏开着时换歌
   lyric_service.load_song(path)：没有 .lrc → 等标签（set_tags）或 2 秒后自动 search_online()
```

### 3.3 歌单增删与存档

```
添加歌曲/目录/拖放 ─► PlayerController.add_files / add_folder
   └─► library.add() ─ songs_added(first, paths) ─► 主窗口：追加行
                     └ invalid_changed(row, True) ─► 主窗口：显示“失效”（文件不存在）
   └─► save_state() ─► playlist.save_state(IceList.json)

移除本曲 ─► PlayerController.remove(row)
   ├─ 正在播放的那首：playback.unload() → library.remove() → song_cleared ─► 主窗口：占位文字
   └─ 其他：library.remove() ─ song_removed(row) ─► 主窗口：删除行；当前行号自动跟随

启动：PlayerController(state_file) 读 IceList.json（不写回）；主窗口创建时从
controller 的当前状态画出歌单、音量、播放模式。关闭：PlayerController.shutdown() 保存并停止。
```

## 4. 各模块职责与核心接口

### `PlayerController`（core/controller.py）—— 界面的唯一入口

| 方法 | 作用 |
|------|------|
| `add_files(paths, save=True)` / `add_folder(dir)` | 添加歌曲 / 目录（去重，不存在的标“失效”） |
| `remove(row)` / `clear()` | 移除本曲 / 移除所有（删正在播放的歌会先停止） |
| `open_and_play(path)` | 命令行、“打开方式”、第二次启动传来的文件 |
| `play_index(row)` | 播放某一行；文件不存在时标“失效”并返回 False |
| `play()` / `pause()` / `toggle()` | 播放（继续/重播/从头开始）、淡出暂停、空格键切换 |
| `next()` / `previous()` | 按播放模式切歌，跳过不存在的文件 |
| `seek(ms, resume=False)` | 跳转进度（进度条松开时 resume=True） |
| `set_mode(mode)` / `set_volume(v)` | 播放模式（保存）/ 音量 0-100 |
| `save_state()` / `shutdown()` | 存档 / 关闭时保存并停止 |

信号：`song_started(row, path)`、`song_info_changed(SongInfo)`、`song_cleared()`、
`playing_changed(bool)`、`position_changed(ms)`、`duration_changed(ms)`、`mode_changed(int)`、
`volume_changed(int)`。属性：`library`、`playback`、`lyrics`（只读或连接信号）、`play_mode`、`state_file`。

### `SongLibrary`（core/library.py）—— 歌曲管理

`files`、`current_index`；`add(paths)`、`remove(row)`、`clear()`、`set_current(row)`、`current_path()`、
`index_of(path)`、`mark_invalid(row, bool)`、`is_invalid(row)`；
信号 `songs_added`、`song_removed`、`cleared`、`current_changed`、`invalid_changed`。
函数 `audio_files_in(folder)`：目录下的音频文件（按名排序，不递归）。

### `PlaybackController`（core/playback.py）—— 播放

`load(path)`、`play()`、`pause_with_fade()`（约 1 秒淡出）、`restart()`、`unload()`、`seek(ms)`、
`set_volume(v)`、`volume()`、`is_playing()` / `is_paused()` / `is_stopped()`、`position()`、`duration()`、
`metadata()`；信号 `playing_changed`、`position_changed`、`duration_changed`、`ended`、`invalid`、
`error`、`metadata_changed`、`volume_changed`。

### `LyricService`（core/lyric_service.py）—— 歌词

`load_song(path)`、`clear()`、`set_tags(title_tag, artist, display_title)`、`update_position(ms)`、
`set_bar_visible(bool)`、`search_online()`；信号 `text_changed(str)`（歌词栏应显示的文字）；
属性 `lyrics`（`Lyrics` 时间轴）。常量 `LYRIC_SEARCHING`、`LYRIC_NOT_FOUND`、`LYRIC_FAILED`、
`AUTO_LYRIC_WAIT_MS`。

### 纯 Python 模块

| 模块 | 内容 |
|------|------|
| `lrc.py` | `parse_lrc`、`load_lrc_for`、`save_lrc_for`、`Lyrics.line_at(ms)`、编码识别 `_decode` |
| `lrclib.py` | `search_terms`、`search_lrclib`（歌名+歌手 → 只用歌名）、`pick_lyrics`（按时长选版本） |
| `playlist.py` | `PlayMode`、`next_index`、`previous_index`、`is_audio`、`load_state` / `save_state` |
| `tags.py` | `read_tags`（mutagen）、`decode_legacy`（旧 GBK/Shift-JIS 标签修复） |

### 界面层

| 模块 | 职责 | 对外接口 |
|------|------|----------|
| `main_window.py` `IcePlayer(controller)` | 主窗口布局；把按钮、菜单、拖放、快捷键转给 controller；按信号刷新 | `add_files`、`remove_row`、`clear_list`、`open_files`、`open_dir`、`open_and_play`、`play_index`、`next_clicked`、`previous_clicked`、`play_clicked`、`pause_clicked`、`toggle_play`、`set_play_mode`、`set_volume`、`toggle_lyrics`、`enter_mini_mode`、`bring_to_front`、`set_playlist_alpha`；只读属性 `files`、`current_index`、`play_mode`、`lyrics`、`media`、`audio`、`state_file` |
| `mini_window.py` `MiniWindow(controller)` | 迷你窗口 | `show_mini()`、`set_playing()`；信号 `back_requested`、`lyrics_requested`、`quit_requested` |
| `lyric_window.py` `LyricWindow()` | 桌面歌词栏 | `set_text()`、`text()`；信号 `visibility_changed(bool)` |
| `about_dialog.py` `AboutDialog(parent)` | 关于：版本号、检查更新按钮（调用 `core/update_check.UpdateCheck`，每次打开重置） | `version_label`、`update_button`、`update_status` |
| `widgets.py` | 通用控件与皮肤资源 | `IceButton`、`ScrollingLabel`、`SeekSlider`、`VolumeButton`、`PlaylistTable`、`pixmap()` |

## 5. 扩展指南

- **新增歌词源**（多源歌词库）：在 `core/` 新增适配器（与 `lrclib.py` 同级），由 `LyricService`
  调用；界面只需要显示 `LyricService` 发出的结果，不用改主窗口的播放代码。
- **新增窗口**：放在 `ui/`，构造时传入 `PlayerController`，只连接它的信号、调用它的方法。
- **新增业务功能**：放在 `core/`，用信号通知界面；先写不依赖窗口的单元测试（见 `tests/test_core.py`）。

## 6. 命名规范

| 对象 | 规则 | 例子 |
|------|------|------|
| 类 | `PascalCase` | `PlayerController`、`SongLibrary`、`LyricWindow` |
| 函数、方法、变量、参数、属性 | `snake_case`，完整有意义的单词 | `play_index`、`current_row`、`volume_slider`、`format_time` |
| 模块级常量 | `UPPER_SNAKE_CASE`（PEP 8） | `PLAYLIST_ALPHA`、`AUTO_LYRIC_WAIT_MS`、`RESOURCE_DIR` |
| Qt 回调重写 | 必须沿用 Qt 的 camelCase，否则 Qt 不会调用 | `paintEvent`、`closeEvent`、`mousePressEvent` |

- **禁止**生僻/自定义缩写：如 `mgr`、`trk`、`btn`、`pb`、`md`、`idx`、`pal`、`opt`、`sock`、`fmt`。
- **允许**的通用缩写：`ui`、`id`/`id3`、`url`、`lrc`、`dir`、`ACK`；时间单位后缀 `_ms`
  （如 `position_ms`）；循环下标 `i`；像素坐标 `x`。

## 7. 重构记录

- 拆分前：`player.py`（960 行）同时负责界面、播放、歌单、歌词搜索；`mini.py` 直接调用主窗口；
  `lyrics.py` 混合 LRC 解析、网络搜索和界面控件。
- 功能和界面未改变：原有 436 个测试全部通过（只改了导入路径和被移动的内部方法名）；
  重构前后渲染的主窗口截图逐像素相同（0 / 467,400 像素不同）。
- 新增 55 个测试：`tests/test_core.py`（业务层，不创建任何窗口）、`tests/test_architecture.py`（依赖边界）。
