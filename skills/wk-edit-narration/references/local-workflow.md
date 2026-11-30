# 本地定位与导出

在临时目录生成分析与中间文件。下面的 `$input` 指本轮输入音频，`$work` 指已经创建的临时目录，`$skill_dir` 指技能所在目录，`$output` 指待导出的成品路径。

## 1. 解码到统一 PCM 时间轴并定位切口

`.m4a`/AAC/MP3 等封装可能带容器起始偏移（`start`）或编码填充。先同步解码出分析文件 `asr.wav` 和剪辑工作文件 `edit-input.wav`，保证转写、能量分析、切口区间与渲染共用同一条精确 PCM 时间轴：

```sh
ffprobe -v error -select_streams a:0 \
  -show_entries stream=codec_name,sample_rate,channels,bit_rate:format=duration -of json "$input"
ffmpeg -nostdin -n -i "$input" -map 0:a:0 -ar 16000 -ac 1 -c:a pcm_s16le "$work/asr.wav"
ffmpeg -nostdin -n -i "$input" -map 0:a:0 -c:a pcm_s16le "$work/edit-input.wav"
ffmpeg -nostdin -hide_banner -nostats -i "$work/edit-input.wav" \
  -map 0:a:0 -af 'silencedetect=noise=-38dB:d=0.15' -f null - 2> "$work/silence.log"
```

使用本地 `whisper-cli`（若不在 `$PATH` 中，可排查 `~/.cache/whisper.cpp/` 等常见本地目录）带词级时间戳转写。长口播或密集重读时加上 `-mc 0` 关闭跨段上下文，可避免模型陷入整段复读幻觉：

```sh
whisper-cli -m /path/to/ggml-small.bin -l zh -mc 0 -ojf -of "$work/asr" -f "$work/asr.wav"
```

转写仍可能合并相邻重读或拉伸时间戳，结合随附的 `analyze_audio.py` 查看 10 ms RMS 分位数与语音段起止，比对语音段时长与字数；有疑点时直接截取短片段试听确认：

```sh
python3 "$skill_dir/scripts/analyze_audio.py" bursts "$work/edit-input.wav" --start 0 --end 120
ffmpeg -nostdin -y -ss 103 -to 143 -i "$work/edit-input.wav" -c:a libmp3lame -b:a 128k "$work/check.mp3"
```

## 2. 校验与渲染去重区间

`cuts.json` 是按工作 WAV 时间轴升序排列、互不重叠的 `[起始秒, 结束秒]` 数组，例如 `[[6.70, 8.85], [10.45, 12.60]]`。渲染前先校验边界响度（确认两端均落在安静区，避免切到清辅音或尾音）：

```sh
python3 "$skill_dir/scripts/analyze_audio.py" validate-cuts "$work/edit-input.wav" "$work/cuts.json"
python3 "$skill_dir/scripts/render_cuts.py" "$work/edit-input.wav" "$work/cuts.json" "$work/edited.wav"
```

`render_cuts.py` 要求单声道或双声道 16 位 PCM WAV，且不会覆盖已有输出文件；需要重新渲染时先删除旧的 `$work/edited.wav`。

## 3. 节奏优化（修剪至统一静音时长）

在无损去重版 `$work/edited.wav` 上继续做统一静音修剪（以目标 `0.26 s` 为例）：

```sh
python3 "$skill_dir/scripts/analyze_audio.py" pace-cuts "$work/edited.wav" "$work/pace_cuts.json" --target 0.26
python3 "$skill_dir/scripts/render_cuts.py" "$work/edited.wav" "$work/pace_cuts.json" "$work/paced.wav"
python3 "$skill_dir/scripts/analyze_audio.py" check-silences "$work/paced.wav" --target 0.26
```

`pace-cuts` 默认采用 `-48 dB` 门限并自动吸收长静音内孤立的微弱杂音（`<= 0.12 s` 且峰值 `< -38 dB`），将内部静音按前 `54%`（字尾衰减）+ 后 `46%`（字头起音）保留 `0.26 s`；如需保留片头片尾原始静音可加 `--keep-ends`。

## 4. 导出与成品核验

从无损中间文件（`$work/edited.wav` 或 `$work/paced.wav`）按目标格式单次编码，避免二次有损压缩：

```sh
# 导出 M4A (AAC 192 kbps)
ffmpeg -nostdin -y -i "$work/edited.wav" -c:a aac -b:a 192k -movflags +faststart "$output"

# 或导出 MP3 (192 kbps)
ffmpeg -nostdin -y -i "$work/edited.wav" -c:a libmp3lame -b:a 192k "$output"

# 核验解码与时长
ffprobe -v error -select_streams a:0 \
  -show_entries stream=codec_name,sample_rate,channels,bit_rate:format=duration -of json "$output"
ffmpeg -nostdin -v error -xerror -i "$output" -map 0:a:0 -f null -
```

对去重成品建议重采样无损中间文件后再跑一次 `-mc 0` 转写逐句核对文稿，并抽取紧凑接缝短片段直接试听。向用户标注待复核时间点时，需用原时间点减去此前所有已删除区间之和，换算为成品时间轴。
