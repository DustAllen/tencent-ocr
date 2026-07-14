"""
ComfyUI custom node: Tencent Cloud CI Video Enhancement

Enhances a video using Tencent Cloud Cloud Infinite (CI) video quality
enhancement: super resolution, color enhancement and frame interpolation.

The input video is uploaded to COS as a temporary file, an asynchronous
VideoEnhance job is submitted, polled until completion, and the resulting
video is downloaded and returned as a ComfyUI VIDEO object.
"""

import os
import io
import time
import uuid
import tempfile
import xml.etree.ElementTree as ET

import requests
import folder_paths
from comfy_api.latest import InputImpl
from dotenv import load_dotenv
from qcloud_cos import CosConfig, CosS3Client
from qcloud_cos.cos_auth import CosS3Auth


# Load .env from the node folder so users can store credentials outside the workflow
_NODE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_PATH = os.path.join(_NODE_DIR, ".env")
if os.path.isfile(_ENV_PATH):
    load_dotenv(_ENV_PATH)


class TencentVideoEnhanceNode:
    """
    Enhances a video via Tencent Cloud CI VideoEnhance.

    Supported enhancements (all independently toggleable):
      - SuperResolution
      - ColorEnhance
      - FrameEnhance (frame interpolation)
    """

    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "video": ("VIDEO",),
                "enable_super_resolution": ("BOOLEAN", {"default": True}),
                "enable_color_enhance": ("BOOLEAN", {"default": True}),
                "enable_frame_enhance": ("BOOLEAN", {"default": True}),
            },
            "optional": {
                "output_format": (["mp4", "webm"], {"default": "mp4"}),
                "video_codec": (["H.264", "H.265", "VP8", "VP9"], {"default": "H.264"}),
                "poll_interval": ("INT", {"default": 5, "min": 2, "max": 60}),
                "max_polls": ("INT", {"default": 120, "min": 1, "max": 720}),
                "secret_id": ("STRING", {"multiline": False, "default": ""}),
                "secret_key": ("STRING", {"multiline": False, "default": ""}),
                "region": ("STRING", {"multiline": False, "default": ""}),
                "bucket": ("STRING", {"multiline": False, "default": ""}),
            },
        }

    RETURN_TYPES = ("VIDEO",)
    RETURN_NAMES = ("video",)
    FUNCTION = "enhance_video"
    CATEGORY = "Tencent OCR"

    def enhance_video(
        self,
        video,
        enable_super_resolution: bool,
        enable_color_enhance: bool,
        enable_frame_enhance: bool,
        output_format: str = "mp4",
        video_codec: str = "H.264",
        poll_interval: int = 5,
        max_polls: int = 120,
        secret_id: str = "",
        secret_key: str = "",
        region: str = "",
        bucket: str = "",
    ):
        # Reload .env at execution time and allow node-level overrides.
        if os.path.isfile(_ENV_PATH):
            load_dotenv(_ENV_PATH, override=True)

        secret_id = secret_id.strip() or os.getenv("TENCENT_SECRET_ID", "")
        secret_key = secret_key.strip() or os.getenv("TENCENT_SECRET_KEY", "")
        region = region.strip() or os.getenv("TENCENT_REGION", "")
        bucket = bucket.strip() or os.getenv("TENCENT_BUCKET", "")

        missing = []
        if not secret_id:
            missing.append("TENCENT_SECRET_ID")
        if not secret_key:
            missing.append("TENCENT_SECRET_KEY")
        if not region:
            missing.append("TENCENT_REGION")
        if not bucket:
            missing.append("TENCENT_BUCKET")

        if missing:
            raise ValueError(
                "Missing Tencent Cloud credentials: " + ", ".join(missing) + ". "
                "Either fill them in the node inputs or set them in .env."
            )

        enabled_features = [
            enable_super_resolution,
            enable_color_enhance,
            enable_frame_enhance,
        ]
        if not any(enabled_features):
            raise ValueError(
                "At least one enhancement feature must be enabled."
            )

        # Resolve input video source to a local file path.
        input_path = self._resolve_input_video(video)
        input_ext = os.path.splitext(input_path)[1].lstrip(".") or "mp4"

        # Initialize COS client.
        cos_config = CosConfig(Region=region, SecretId=secret_id, SecretKey=secret_key)
        cos_client = CosS3Client(cos_config)

        job_uuid = uuid.uuid4().hex
        input_key = f"comfyui-temp/video-enhance-input-{job_uuid}.{input_ext}"
        output_key = f"comfyui-temp/video-enhance-output-{job_uuid}.{output_format}"

        # Upload input video.
        try:
            cos_client.put_object(
                Bucket=bucket,
                Body=open(input_path, "rb"),
                Key=input_key,
            )
        finally:
            # Clean up the temporary local copy if we created one from a BytesIO source.
            if getattr(video, "_temp_local_path", None) == input_path:
                try:
                    os.remove(input_path)
                except OSError:
                    pass

        # Build and submit the VideoEnhance job.
        job_xml = self._build_job_xml(
            input_key=input_key,
            output_key=output_key,
            region=region,
            bucket=bucket,
            output_format=output_format,
            video_codec=video_codec,
            enable_super_resolution=enable_super_resolution,
            enable_color_enhance=enable_color_enhance,
            enable_frame_enhance=enable_frame_enhance,
        )

        host = f"{bucket}.ci.{region}.myqcloud.com"
        base_url = f"https://{host}"
        submit_url = f"{base_url}/jobs"

        headers = {"Content-Type": "application/xml"}
        auth = CosS3Auth(cos_config, key="/jobs")

        resp = requests.post(
            submit_url,
            data=job_xml.encode("utf-8"),
            headers=headers,
            auth=auth,
            timeout=30,
        )
        resp.raise_for_status()

        job_id = self._parse_job_id(resp.text)
        if not job_id:
            raise RuntimeError("Failed to obtain JobId from submit response.")

        print(f"[TencentVideoEnhanceNode] Submitted job {job_id}")

        # Poll until completion.
        job_detail = self._poll_job(
            base_url=base_url,
            cos_config=cos_config,
            job_id=job_id,
            poll_interval=poll_interval,
            max_polls=max_polls,
        )

        state = job_detail.get("State", "").lower()
        if state == "failed":
            code = job_detail.get("Code", "Unknown")
            message = job_detail.get("Message", "No error message")
            raise RuntimeError(f"Video enhance job failed: {code} - {message}")

        if state != "success":
            raise RuntimeError(
                f"Video enhance job did not complete in time. Final state: {state}"
            )

        # Download result to ComfyUI output directory.
        output_path = self._download_result(
            cos_client=cos_client,
            bucket=bucket,
            output_key=output_key,
            output_format=output_format,
        )

        print(f"[TencentVideoEnhanceNode] Enhanced video saved to: {output_path}")

        return (InputImpl.VideoFromFile(output_path),)

    def _resolve_input_video(self, video) -> str:
        """Return a local file path for the input video source."""
        source = video.get_stream_source()
        if isinstance(source, str) and os.path.isfile(source):
            return source

        if isinstance(source, io.BytesIO):
            source.seek(0)
            suffix = ".mp4"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(source.read())
                tmp_path = tmp.name
            # Tag the path so enhance_video can clean it up after upload.
            video._temp_local_path = tmp_path
            return tmp_path

        raise TypeError(f"Unsupported video source type: {type(source)}")

    def _build_job_xml(
        self,
        input_key: str,
        output_key: str,
        region: str,
        bucket: str,
        output_format: str,
        video_codec: str,
        enable_super_resolution: bool,
        enable_color_enhance: bool,
        enable_frame_enhance: bool,
    ) -> str:
        request_el = ET.Element("Request")

        tag_el = ET.SubElement(request_el, "Tag")
        tag_el.text = "VideoEnhance"

        input_el = ET.SubElement(request_el, "Input")
        object_el = ET.SubElement(input_el, "Object")
        object_el.text = input_key

        operation_el = ET.SubElement(request_el, "Operation")

        video_enhance_el = ET.SubElement(operation_el, "VideoEnhance")

        # Transcode container is mandatory.
        transcode_el = ET.SubElement(video_enhance_el, "Transcode")
        container_el = ET.SubElement(transcode_el, "Container")
        format_el = ET.SubElement(container_el, "Format")
        format_el.text = output_format

        video_el = ET.SubElement(transcode_el, "Video")
        codec_el = ET.SubElement(video_el, "Codec")
        codec_el.text = video_codec

        # Preserve audio track; otherwise the output will be mute.
        audio_el = ET.SubElement(transcode_el, "Audio")
        audio_codec_el = ET.SubElement(audio_el, "Codec")
        audio_codec_el.text = "aac"
        audio_sample_rate_el = ET.SubElement(audio_el, "SampleRate")
        audio_sample_rate_el.text = "44100"
        audio_bitrate_el = ET.SubElement(audio_el, "Bitrate")
        audio_bitrate_el.text = "128"
        audio_channels_el = ET.SubElement(audio_el, "Channels")
        audio_channels_el.text = "2"

        # Optional enhancements.
        if enable_super_resolution:
            super_res_el = ET.SubElement(video_enhance_el, "SuperResolution")
            version_el = ET.SubElement(super_res_el, "Version")
            version_el.text = "Enhance"

        if enable_color_enhance:
            color_el = ET.SubElement(video_enhance_el, "ColorEnhance")
            contrast_el = ET.SubElement(color_el, "Contrast")
            contrast_el.text = "auto"
            correction_el = ET.SubElement(color_el, "Correction")
            correction_el.text = "auto"
            saturation_el = ET.SubElement(color_el, "Saturation")
            saturation_el.text = "auto"

        if enable_frame_enhance:
            frame_el = ET.SubElement(video_enhance_el, "FrameEnhance")
            doubling_el = ET.SubElement(frame_el, "FrameDoubling")
            doubling_el.text = "true"

        output_el = ET.SubElement(operation_el, "Output")
        output_region_el = ET.SubElement(output_el, "Region")
        output_region_el.text = region
        output_bucket_el = ET.SubElement(output_el, "Bucket")
        output_bucket_el.text = bucket
        output_object_el = ET.SubElement(output_el, "Object")
        output_object_el.text = output_key

        return ET.tostring(request_el, encoding="unicode")

    def _parse_job_id(self, response_text: str) -> str:
        root = ET.fromstring(response_text)
        for job_detail in root.findall("JobsDetail"):
            job_id = job_detail.findtext("JobId", "")
            if job_id:
                return job_id
        return ""

    def _poll_job(
        self,
        base_url: str,
        cos_config: CosConfig,
        job_id: str,
        poll_interval: int,
        max_polls: int,
    ) -> dict:
        query_url = f"{base_url}/jobs/{job_id}"
        auth = CosS3Auth(cos_config, key=f"/jobs/{job_id}")

        for attempt in range(max_polls):
            resp = requests.get(
                query_url,
                headers={"Content-Type": "application/xml"},
                auth=auth,
                timeout=30,
            )
            resp.raise_for_status()

            job_detail = self._parse_job_detail(resp.text)
            state = job_detail.get("State", "").lower()
            progress = job_detail.get("Progress", "0")
            print(
                f"[TencentVideoEnhanceNode] Job {job_id} state: {state}, "
                f"progress: {progress}% (poll {attempt + 1}/{max_polls})"
            )

            if state in ("success", "failed"):
                return job_detail

            time.sleep(poll_interval)

        return job_detail

    def _parse_job_detail(self, response_text: str) -> dict:
        root = ET.fromstring(response_text)
        job_detail = root.find("JobsDetail")
        if job_detail is None:
            return {}

        return {
            "JobId": job_detail.findtext("JobId", ""),
            "State": job_detail.findtext("State", ""),
            "Progress": job_detail.findtext("Progress", "0"),
            "Code": job_detail.findtext("Code", ""),
            "Message": job_detail.findtext("Message", ""),
        }

    def _download_result(
        self,
        cos_client: CosS3Client,
        bucket: str,
        output_key: str,
        output_format: str,
    ) -> str:
        output_dir = folder_paths.get_output_directory()
        filename = f"tencent_enhanced_{uuid.uuid4().hex}.{output_format}"
        output_path = os.path.join(output_dir, filename)

        response = cos_client.get_object(Bucket=bucket, Key=output_key)
        with open(output_path, "wb") as f:
            f.write(response["Body"].get_raw_stream().read())

        return output_path


NODE_CLASS_MAPPINGS = {
    "TencentVideoEnhanceNode": TencentVideoEnhanceNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "TencentVideoEnhanceNode": "Tencent Video Enhance",
}
