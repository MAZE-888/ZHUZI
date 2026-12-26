"""商家短视频流水线：声音克隆 + 数字人驱动 + FFmpeg 字幕合成。

原代码由 Gemini 生成，Muse 修复了以下 bug（修改处以 [FIX] 标注）：
1. SceneSpec.voice_iD 大小写错误 -> voice_id（原代码 _process_scene 引用 scene.voice_id 会报错）
2. SceneSpec 缺 avatar_video_path / composed_clip_path 字段（原代码动态赋值，dataclass 无声明）
3. run() 只取第一个场景成片，多场景未拼接 -> 增加 FFmpeg concat 拼接
4. DigitalHumanClient.wait_and_download 未处理 failed 状态，会空转到超时
5. compose_scene 字幕路径转义补全

推荐服务（2026-12 调研，见 README 对比表）：
- 声音克隆：MiniMax Speech 2.8（中文强、10秒样本克隆、$1.50/音色 +
  Turbo $60/百万字符）。接口：POST /v1/files/upload -> /v1/voice_clone -> /v1/t2a_v2
- 口型驱动：HeyGen Lipsync API（Speed $0.84/分钟、Precision $1.74/分钟，
  无需订阅、最低充$5）。接口：POST /v3/lipsyncs -> GET /v3/lipsyncs/{id}
  注意 HeyGen 需要公网可访问的视频/音频 URL（或先上传 asset 拿 asset_id），
  本地文件需先传到对象存储（如 Cloudflare R2）再把 URL 填入 SceneSpec。
- 备选：量大后自建 MuseTalk 云GPU（MIT，约4GB显存，成本约$0.006/分钟视频，
  但256px人脸区、需运维）；声音备选 Fish Audio / 本地 Qwen3-TTS（零边际成本）。

密钥只从环境变量读，禁止写死在代码里。未注册付费账号前本代码为接口骨架，
字段以各服务官方文档为准，接入时需用真实账号小额验证一次。
"""

import asyncio
import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Dict, Any
import httpx

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)
logger = logging.getLogger("ShortVideoPipeline")


# ============================================================
# 1. 配置与数据模型
# ============================================================

@dataclass
class APIConfig:
    # MiniMax（国内站 api.minimaxi.com / 国际站 api.minimax.io，按账号区域选）
    minimax_api_base: str = os.getenv("MINIMAX_API_BASE", "https://api.minimax.io")
    minimax_api_key: str = os.getenv("MINIMAX_API_KEY", "")
    minimax_model: str = os.getenv("MINIMAX_MODEL", "speech-2.8-turbo")  # hd 更贵更稳

    # HeyGen Lipsync
    heygen_api_base: str = os.getenv("HEYGEN_API_BASE", "https://api.heygen.com")
    heygen_api_key: str = os.getenv("HEYGEN_API_KEY", "")
    heygen_mode: str = os.getenv("HEYGEN_MODE", "speed")  # speed $0.84/min | precision $1.74/min

    max_concurrency: int = 3
    request_timeout: float = 60.0
    poll_interval: float = 5.0
    max_poll_attempts: int = 120


@dataclass
class SceneSpec:
    scene_id: str
    text: str
    voice_id: str  # [FIX] 原为 voice_iD，与引用处不一致
    avatar_id: str = ""  # HeyGen 方案不用 avatar_id，保留兼容
    # HeyGen 需要公网 URL：商家实拍正脸视频 + 克隆音频先传对象存储
    source_video_url: Optional[str] = None
    audio_url: Optional[str] = None
    b_roll_path: Optional[str] = None
    subtitle_text: Optional[str] = None
    target_duration: Optional[float] = None
    # [FIX] 补声明流水线回填字段
    avatar_video_path: Optional[str] = None
    composed_clip_path: Optional[str] = None


@dataclass
class PipelineJob:
    job_id: str
    scenes: List[SceneSpec]
    output_dir: str = "./outputs"
    bgm_path: Optional[str] = None
    bgm_volume: float = 0.12
    resolution: str = "1080x1920"
    fps: int = 30
    burn_subtitles: bool = True


# ============================================================
# 2. 声音克隆客户端
# ============================================================
class VoiceCloneClient:
    """MiniMax 声音克隆 + T2A 合成。

    流程：upload(purpose=voice_clone) -> voice_clone(自定义 voice_id)
         -> t2a_v2(model, text, voice_setting.voice_id) 返回 hex 编码音频。
    克隆音色 $1.50/个（首次合成时扣费），7天不用会被删，需定期保活或重克隆。
    样本要求：mp3/m4a/wav，10秒-5分钟，<=20MB。只克隆本人/已授权声音。
    """

    def __init__(self, config: APIConfig, http_client: httpx.AsyncClient):
        self.config = config
        self.base = config.minimax_api_base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {config.minimax_api_key}"}
        self.client = http_client

    async def clone_voice(self, name: str, ref_audio_path: str) -> str:
        # 1) 上传样本
        with open(ref_audio_path, "rb") as f:
            resp = await self.client.post(
                f"{self.base}/v1/files/upload",
                headers=self.headers,
                data={"purpose": "voice_clone"},
                files={"file": (Path(ref_audio_path).name, f)},
            )
        resp.raise_for_status()
        file_id = resp.json()["file"]["file_id"]
        # 2) 克隆为自定义 voice_id（8-256字符，字母开头）
        voice_id = f"merchant_{name}"[:64]
        resp = await self.client.post(
            f"{self.base}/v1/voice_clone",
            headers={**self.headers, "Content-Type": "application/json"},
            json={"file_id": file_id, "voice_id": voice_id},
        )
        resp.raise_for_status()
        return voice_id

    async def synthesize_tts(self, voice_id: str, text: str, save_path: str) -> str:
        resp = await self.client.post(
            f"{self.base}/v1/t2a_v2",
            headers={**self.headers, "Content-Type": "application/json"},
            json={
                "model": self.config.minimax_model,
                "text": text,
                "stream": False,
                "voice_setting": {"voice_id": voice_id, "speed": 1.0, "vol": 1.0, "pitch": 0},
                "audio_setting": {"sample_rate": 44100, "bitrate": 128000, "format": "mp3"},
            },
        )
        resp.raise_for_status()
        data = resp.json()
        audio_hex = data["data"]["audio"]  # MiniMax 返回 hex 编码音频
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        Path(save_path).write_bytes(bytes.fromhex(audio_hex))
        return save_path


# ============================================================
# 3. AI 数字人驱动客户端
# ============================================================
class DigitalHumanClient:
    """HeyGen Lipsync：把克隆音频贴到商家实拍正脸视频上并重驱动口型。

    POST /v3/lipsyncs {video:{url}, audio:{url}, mode} -> data.lipsync_id
    GET  /v3/lipsyncs/{id} 轮询 status=completed 后取结果视频 URL 下载。
    Speed 适合单人正脸（转头>45度会漂），Precision 适合侧脸/遮挡。
    输入必须是公网 HTTPS URL 或 HeyGen asset_id，本地文件先传对象存储。
    """

    def __init__(self, config: APIConfig, http_client: httpx.AsyncClient):
        self.config = config
        self.base = config.heygen_api_base.rstrip("/")
        self.headers = {"X-Api-Key": config.heygen_api_key, "Content-Type": "application/json"}
        self.client = http_client

    async def submit_render(self, scene: SceneSpec) -> str:
        if not scene.source_video_url or not scene.audio_url:
            raise ValueError("HeyGen 需要 source_video_url 与 audio_url（公网HTTPS，先传对象存储）")
        resp = await self.client.post(
            f"{self.base}/v3/lipsyncs",
            headers=self.headers,
            json={
                "video": {"url": scene.source_video_url},
                "audio": {"url": scene.audio_url},
                "mode": self.config.heygen_mode,
            },
        )
        resp.raise_for_status()
        return resp.json()["data"]["lipsync_id"]

    async def wait_and_download(self, task_id: str, save_path: str) -> str:
        for _ in range(self.config.max_poll_attempts):
            resp = await self.client.get(f"{self.base}/v3/lipsyncs/{task_id}", headers=self.headers)
            resp.raise_for_status()
            data = resp.json().get("data", {})
            status = data.get("status")
            if status == "completed":
                video_url = data.get("video_url") or data.get("url")
                vid = await self.client.get(video_url)
                vid.raise_for_status()
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                Path(save_path).write_bytes(vid.content)
                return save_path
            if status in ("failed", "error", "cancelled"):
                raise RuntimeError(f"HeyGen 口型渲染失败 id={task_id} detail={data}")
            await asyncio.sleep(self.config.poll_interval)
        raise TimeoutError(f"超时任务 id={task_id}")


# ============================================================
# 4. FFmpeg 自动分剪与引擎
# ============================================================
class FFmpegVideoComposer:

    @staticmethod
    async def _run_cmd(cmd: List[str]) -> str:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"FFmpeg 失败: {' '.join(cmd)}\n{stderr.decode('utf-8', errors='ignore')}"
            )
        return stdout.decode("utf-8", errors="ignore").strip()

    @classmethod
    async def get_duration(cls, media_path: str) -> float:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            media_path,
        ]
        return float(await cls._run_cmd(cmd))

    @staticmethod
    def write_srt(
        text: str, duration: float, srt_path: str, max_chars: int = 16
    ) -> str:
        chunks = [
            text[i : i + max_chars]
            for i in range(0, len(text), max_chars)
        ] or [text]
        seg_dur = duration / len(chunks)

        def fmt_ts(sec: float) -> str:
            h, m = int(sec // 3600), int((sec % 3600) // 60)
            s, ms = int(sec % 60), int((sec - int(sec)) * 1000)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

        lines = [
            f"{i+1}\n{fmt_ts(i*seg_dur)} --> {fmt_ts(min((i+1)*seg_dur, duration))}\n{chunk}\n"
            for i, chunk in enumerate(chunks)
        ]
        Path(srt_path).write_text("\n".join(lines), encoding="utf-8")
        return srt_path

    @classmethod
    async def compose_scene(
        cls,
        scene: SceneSpec,
        work_dir: Path,
        resolution: str = "1080x1920",
        fps: int = 30,
        burn_subtitles: bool = True,
    ) -> str:
        width, height = resolution.split("x")
        out_path = str(work_dir / f"{scene.scene_id}_composed.mp4")
        duration = scene.target_duration or await cls.get_duration(
            scene.avatar_video_path
        )
        vf_filts = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            f"fps={fps}",
        ]
        if burn_subtitles:
            srt_path = str(work_dir / f"{scene.scene_id}.srt")
            cls.write_srt(scene.subtitle_text or scene.text, duration, srt_path)
            # [FIX] 转义单引号与冒号，避免 filter 解析失败
            esc = srt_path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
            vf_filts.append(
                f"subtitles='{esc}':force_style='FontSize=20,PrimaryColour=&HFFFFFF&,OutlineColour=&H000000&,Outline=2,Alignment=2,MarginV=120'"
            )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            scene.avatar_video_path,
            "-t",
            f"{duration:.3f}",
            "-vf",
            ",".join(vf_filts),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            out_path,
        ]
        await cls._run_cmd(cmd)
        return out_path

    @classmethod
    async def concat_scenes(cls, clip_paths: List[str], dest: str) -> str:
        """[FIX] 多场景拼接：原 run() 只取第一个场景。"""
        if len(clip_paths) == 1:
            Path(clip_paths[0]).replace(dest)
            return dest
        list_file = Path(dest).with_suffix(".concat.txt")
        list_file.write_text(
            "\n".join(f"file '{Path(p).resolve()}'" for p in clip_paths),
            encoding="utf-8",
        )
        await cls._run_cmd([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file), "-c", "copy", dest,
        ])
        return dest


# ============================================================
# 5. 全链路业务执行
# ============================================================
class ShortVideoPipeline:

    def __init__(self, config: APIConfig):
        self.config = config
        self.semaphore = asyncio.Semaphore(config.max_concurrency)

    async def _process_scene(
        self,
        scene: SceneSpec,
        work_dir: Path,
        voice_client: VoiceCloneClient,
        avatar_client: DigitalHumanClient,
        job: PipelineJob,
    ) -> SceneSpec:
        async with self.semaphore:
            audio_path = str(work_dir / f"{scene.scene_id}.mp3")
            await voice_client.synthesize_tts(
                scene.voice_id, scene.text, audio_path
            )
            # TODO 接入时：把 audio_path 传对象存储后回填 scene.audio_url
            task_id = await avatar_client.submit_render(scene)
            scene.avatar_video_path = await avatar_client.wait_and_download(
                task_id, str(work_dir / f"{scene.scene_id}_avatar.mp4")
            )
            scene.composed_clip_path = await FFmpegVideoComposer.compose_scene(
                scene,
                work_dir,
                resolution=job.resolution,
                fps=job.fps,
                burn_subtitles=job.burn_subtitles,
            )
            return scene

    async def run(self, job: PipelineJob) -> str:
        work_dir = Path(job.output_dir) / job.job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(
            timeout=self.config.request_timeout
        ) as client:
            vc = VoiceCloneClient(self.config, client)
            dh = DigitalHumanClient(self.config, client)
            tasks = [
                self._process_scene(s, work_dir, vc, dh, job)
                for s in job.scenes
            ]
            scenes = await asyncio.gather(*tasks)
        dest = str(work_dir / f"{job.job_id}_final.mp4")
        # [FIX] 按场景顺序拼接全部成片，而非只取第一个
        await FFmpegVideoComposer.concat_scenes(
            [s.composed_clip_path for s in scenes], dest
        )
        return dest


async def main():
    cfg = APIConfig()
    job = PipelineJob(
        job_id="demo_test",
        scenes=[
            SceneSpec(
                scene_id="s1",
                text="欢迎光临，本店主打特色好物。",
                voice_id="v1",
                avatar_id="a1",
            )
        ],
    )
    res = await ShortVideoPipeline(cfg).run(job)
    print("生成:", res)


if __name__ == "__main__":
    asyncio.run(main())
