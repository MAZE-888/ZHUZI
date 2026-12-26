# 商家短视频流水线 (merchant-video-pipeline)

商家实拍正脸视频 + 台词 → 克隆声音合成 → 口型重驱动 → FFmpeg 竖屏/字幕 → 成片。
原代码 Gemini 生成，Muse 修复 bug 并把占位 API 换成推荐服务真实接口骨架
（MiniMax 克隆 + HeyGen 口型）。**未注册付费账号、未填密钥，接入时需小额验证。**

## 选型对比（2026-12 调研，价格以官网为准）

### 声音克隆
| 方案 | 中文像度 | 成本 | API/商用 |
|---|---|---|---|
| 本地 Qwen3-TTS | 中上，已实测 | 0边际，CPU约4分钟/条 | Apache-2.0可商用，无需账号 |
| **MiniMax Speech 2.8（推荐）** | 强，国内厂商，普通话/粤语 | 克隆$1.50/音色 + Turbo $60/百万字符（国内站HD ¥3.5/万字） | 10秒样本克隆，API齐全；音色7天不用被删 |
| Fish Audio | 强 | $15/百万UTF-8字节（中文约$45/百万字），Plus $11/月含专业克隆 | 商用条款清晰 |
| ElevenLabs | 强，v4普通话进步大 | Starter $6/月起克隆，API $0.04-0.08/千字符 | 需信用卡，商用清晰 |
| 火山引擎豆包语音 | 强 | 复刻音色槽位138元/个起，合成约0.8元/千字符 | 国内直连，企业协议 |

### 口型/数字人
| 方案 | 清晰度 | 成本 | 说明 |
|---|---|---|---|
| **HeyGen Lipsync（推荐起步）** | 高，1080p | Speed $0.84/分钟，Precision $1.74/分钟，最低充$5无需订阅 | API简单，需公网URL；Speed转头>45°漂移 |
| Sync Labs | 高，sync-3原生4K | lipsync-2 $3/分钟，sync-3 $8/分钟 + 月费$19起去水印 | 贵，适合高要求 |
| D-ID | 中 | Pro约$16/月含15分钟 | 偏照片数字人 |
| MuseTalk自建云GPU | 中，256px人脸区 | GPU约$0.006/分钟视频 + 服务器/运维 | MIT可商用，量大最便宜，安装运维重 |
| LatentSync自建 | 较高，512px | 需18GB显存(1.6版) | Apache-2.0，比MuseTalk慢 |
| 腾讯智影/硅基智能 | 中高 | 企业套餐为主，公开价不透明 | 微信生态/国内销售导向，API门槛高 |

## 成本账（一条25秒，台词约110字）
- MiniMax合成：约¥0.05/条；克隆音色$1.50≈¥11/商家一次性
- HeyGen Speed口型：0.42分钟×$0.84≈¥2.5/条；Precision≈¥5.2/条
- **合计 Speed约¥2.6/条，Precision约¥5.3/条**（不含服务器/存储/售后）
- 卖1000元：含100条Speed成本约¥260+克隆¥11，毛利约¥730；含200条成本约¥530，仍不亏但售后空间小
- 建议：**1000元=程序+克隆+100条口型，续费299元/50条**；无限卖断必亏（云成本按条走）
- 量大（月>2000条）后自建MuseTalk，单条成本降到约¥0.1级

## 配置（环境变量，密钥禁止写死）
| 变量 | 说明 |
|---|---|
| `MINIMAX_API_KEY` / `MINIMAX_API_BASE` / `MINIMAX_MODEL` | MiniMax密钥/区域地址/speech-2.8-turbo或hd |
| `HEYGEN_API_KEY` / `HEYGEN_MODE` | HeyGen密钥/speed或precision |

HeyGen输入需公网HTTPS URL：商家视频与克隆音频先传对象存储（如Cloudflare R2），
把URL填入 `SceneSpec.source_video_url / audio_url`。

## 依赖与运行
Python 3.10+，`pip install httpx`，系统装 ffmpeg/ffprobe。
```bash
export MINIMAX_API_KEY=... HEYGEN_API_KEY=...
python3 short_video_pipeline.py
```
成片输出 `./outputs/<job_id>/<job_id>_final.mp4`（1080x1920）。

合规：只克隆本人或已明确授权的声音/形象，商家签署授权；生成内容按平台规则标注AI。

## 2026-12-26 选型更新：首选闪剪开放API
对比 HeyGen+MiniMax / 阿里云数字人 / 闪剪 / 蝉镜 后选闪剪为首选：
中文原生、数字人+智能剪辑+字幕一体、开放API百元级开通、算力约2.8元/分钟（一分钟口播约2.8元，25秒约1.2元）；
蝉镜API需专业版666元/月且商用授权偏企业版；阿里云数字人有停服时间线、API后付费6元/分钟；
HeyGen+MiniMax质量高但美元支付、需公网URL，保留为备选骨架（本目录代码）。
商家网页产品 merchant-video-app 已新增「数字人版」模式接闪剪骨架
（digital_client.py，密钥环境变量 SHANJIAN_API_KEY，公网后端 PUBLIC_BASE_URL）。
未注册付费：开通后须按 openapi-doc.shanjian.tv 核对接口路径/字段并小额验证一条再卖。
获客方案见 merchant-video-app/获客渠道方案.md。
