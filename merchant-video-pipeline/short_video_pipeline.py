"""商家短视频流水线：声音克隆 + 数字人驱动 + FFmpeg 字幕合成。

原代码由 Gemini 生成，Muse 修复了以下 bug（修改处以 [FIX] 标注）：
1. SceneSpec.voice_iD 大小写错误 -> voice_id（原代码 _process_scene 引用 scene.voice_id 会报错）
2. SceneSpec 缺 avatar_video_path / composed_clip_path 字段（原代码动态赋值，dataclass 无声明）
3. run() 只取第一个场景成片，多场景未拼接 -> 增加 FFmpeg concat 拼接
4. DigitalHumanClient.wait_and_download 未处理 failed 状态，会空转到超时
5. compose_scene 字幕路径转义补全

注意：voice/avatar API 地址为占位示例（example-tts.com / example-avatar.com），
需替换为真实服务并通过环境变量注入密钥后才能运行。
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
    voice_api_base: str = os.getenv("VOICE_API_BASE", "https://api.example-tts.com/v1")
    voice_api_key: str = os.getenv("VOICE_API_KEY", "your_voice_api_key")

    avatar_api_base: str = os.getenv("AVATAR_API_BASE", "https://api.example-avatar.com/v1")
    avatar_api_key: str = os.getenv("AVATAR_API_KEY", "your_avatar_api_key")

    max_concurrency: int = 3
    request_timeout: float = 60.0
    poll_interval: float = 5.0
    max_poll_attempts: int = 120


@dataclass
class SceneSpec:
    scene_id: str
    text: str
    voice_id: str  # [FIX] 原为 voice_iD，与引用处不一致
    avatar_id: str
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

    def __init__(self, config: APIConfig, http_client: httpx.AsyncClient):
        self.base = config.voice_api_base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {config.voice_api_key}"}
        self.client = http_client

    async def clone_voice(self, name: str, ref_audio_path: str) -> str:
        url = f"{self.base}/voices/clone"
        with open(ref_audio_path, "rb") as f:
            files = {"sample": (Path(ref_audio_path).name, f, "audio/wav")}
            data = {"name": name}
            resp = await self.client.post(
                url, headers=self.headers, data=data, files=files
            )
            resp.raise_for_status()
            return resp.json()["voice_id"]

    async def synthesize_tts(self, voice_id: str, text: str, save_path: str) -> str:
        url = f"{self.base}/tts/synthesize"
        payload = {
            "voice_id": voice_id,
            "text": text,
            "format": "mp3",
            "sample_rate": 44100,
        }
        resp = await self.client.post(url, headers=self.headers, json=payload)
        resp.raise_for_status()
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        Path(save_path).write_bytes(resp.content)
        return save_path


# ============================================================
# 3. AI 数字人驱动客户端
# ============================================================
class DigitalHumanClient:

    def __init__(self, config: APIConfig, http_client: httpx.AsyncClient):
        self.config = config
        self.base = config.avatar_api_base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {config.avatar_api_key}"}
        self.client = http_client

    async def submit_render(self, avatar_id: str, audio_path: str) -> str:
        url = f"{self.base}/videos/generate"
        with open(audio_path, "rb") as f:
            files = {"audio": (Path(audio_path).name, f, "audio/mpeg")}
            data = {"avatar_id": avatar_id, "ratio": "9:16", "fps": "30"}
            resp = await self.client.post(
                url, headers=self.headers, data=data, files=files
            )
            resp.raise_for_status()
            return resp.json()["task_id"]

    async def wait_and_download(self, task_id: str, save_path: str) -> str:
        status_url = f"{self.base}/videos/status/{task_id}"
        for attempt in range(1, self.config.max_poll_attempts + 1):
            resp = await self.client.get(status_url, headers=self.headers)
            resp.raise_for_status()
            data = resp.json()
            status = data.get("status")
            if status == "completed":
                vid_resp = await self.client.get(data["video_url"])
                vid_resp.raise_for_status()
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                Path(save_path).write_bytes(vid_resp.content)
                return save_path
            # [FIX] 失败状态立即抛错，避免空转到超时
            if status in ("failed", "error", "cancelled"):
                raise RuntimeError(f"数字人渲染失败 task_id={task_id} status={status} detail={data}")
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
            task_id = await avatar_client.submit_render(
                scene.avatar_id, audio_path
            )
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
