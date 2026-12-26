#!/usr/bin/env python3
"""数字人口播客户端骨架: 首选闪剪开放API, 备选HeyGen+MiniMax(见merchant-video-pipeline).

选型理由(2026-12调研): 闪剪中文原生, 数字人+智能剪辑+字幕一体,
开放API百元级开通, 算力约2.8元/分钟; 蝉镜API需专业版666元/月且商用授权偏企业版;
阿里云数字人有停服时间线且API后付费6元/分钟; HeyGen+MiniMax质量高但美元支付+公网URL.
密钥只读环境变量. 接口路径可由环境变量覆盖, 开通后按官方文档
(openapi-doc.shanjian.tv)核对字段再小额验证, 切勿未验证就对商家承诺.
"""
import json, os, time, urllib.request

class DigitalError(RuntimeError):
    pass

class ShanjianClient:
    def __init__(self):
        self.key = os.getenv("SHANJIAN_API_KEY", "")
        self.base = os.getenv("SHANJIAN_API_BASE", "https://openapi.shanjian.tv").rstrip("/")
        self.paths = {
            "customize": os.getenv("SHANJIAN_PATH_CUSTOMIZE", "/digital-human/customize"),
            "voice_clone": os.getenv("SHANJIAN_PATH_VOICE_CLONE", "/voice/clone"),
            "create": os.getenv("SHANJIAN_PATH_CREATE", "/digital-human/video/create"),
            "status": os.getenv("SHANJIAN_PATH_STATUS", "/task/status"),
        }
        self.mock = os.getenv("DIGITAL_MOCK") == "1"

    def _post(self, path, payload):
        if self.mock:
            return {"mock": True, "task_id": "mock-task", "status": "completed",
                    "video_url": os.getenv("DIGITAL_MOCK_VIDEO_URL", "")}
        if not self.key:
            raise DigitalError("数字人服务未开通: 需开通闪剪开放API并配置SHANJIAN_API_KEY后小额验证")
        req = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.key}",
                     "X-Api-Key": self.key})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            raise DigitalError(f"闪剪API调用失败({path}): {e}; 请按官方文档核对接口路径与字段")

    @staticmethod
    def _task_id(resp):
        d = resp.get("data") or resp
        return d.get("task_id") or d.get("taskId") or d.get("id") or ""

    def customize_avatar(self, name, train_video_url, auth_video_url):
        """训练视频+授权视频定制数字人(闪剪要求授权对象文本)."""
        return self._task_id(self._post(self.paths["customize"], {
            "name": name, "train_video_url": train_video_url,
            "auth_video_url": auth_video_url, "auth_target": "闪剪"}))

    def clone_voice(self, name, audio_url):
        return self._task_id(self._post(self.paths["voice_clone"],
                                        {"name": name, "audio_url": audio_url}))

    def create_video(self, avatar_id, voice_id, text):
        """口播成片: 数字人+克隆声+台词, 字幕由智能剪辑模板烧入."""
        return self._task_id(self._post(self.paths["create"], {
            "avatar_id": avatar_id, "voice_id": voice_id, "text": text,
            "ratio": "9:16", "resolution": "1080p", "subtitle": True}))

    def wait_result(self, task_id, timeout=1800, interval=10):
        if self.mock:
            return os.getenv("DIGITAL_MOCK_VIDEO_URL", "")
        t0 = time.time()
        while time.time() - t0 < timeout:
            d = self._post(self.paths["status"], {"task_id": task_id})
            data = d.get("data") or d
            st = str(data.get("status", "")).lower()
            if st in ("completed", "success", "done", "finished"):
                url = data.get("video_url") or data.get("videoUrl") or data.get("url")
                if url:
                    return url
                raise DigitalError("任务完成但未返回video_url, 需按文档核对字段")
            if st in ("failed", "error", "cancelled"):
                raise DigitalError(f"数字人生成失败: {data}")
            time.sleep(interval)
        raise DigitalError("数字人生成超时")

def download(url, dst):
    if url.startswith("file://"):
        import shutil; shutil.copy(url[7:], dst); return dst
    urllib.request.urlretrieve(url, dst)
    return dst
