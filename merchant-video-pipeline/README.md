# 商家短视频流水线 (merchant-video-pipeline)

声音克隆 + 数字人驱动 + FFmpeg 字幕合成的异步流水线：
商家台词 → 克隆声音合成 → 数字人出镜渲染 → 竖屏裁切/烧字幕 → 多场景拼接成片。

原代码由 Gemini 生成，Muse 修复了字段大小写、缺失字段、单场景拼接、
失败状态空转等问题（代码中以 `[FIX]` 标注）。

## 依赖

- Python 3.10+
- `pip install httpx`
- 系统安装 `ffmpeg` / `ffprobe`

## 配置（环境变量）

| 变量 | 说明 |
|---|---|
| `VOICE_API_BASE` | 声音克隆/TTS 服务地址 |
| `VOICE_API_KEY` | 声音服务密钥 |
| `AVATAR_API_BASE` | 数字人渲染服务地址 |
| `AVATAR_API_KEY` | 数字人服务密钥 |

> ⚠️ 代码中默认的 `api.example-tts.com` / `api.example-avatar.com` 为占位示例，
> 不是真实服务。运行前必须替换为真实的声音克隆与数字人 API，
> 并按其接口文档调整请求/响应字段。

## 运行

```bash
export VOICE_API_BASE=https://... VOICE_API_KEY=...
export AVATAR_API_BASE=https://... AVATAR_API_KEY=...
python3 short_video_pipeline.py
```

成片输出到 `./outputs/<job_id>/<job_id>_final.mp4`（1080x1920 竖屏）。
