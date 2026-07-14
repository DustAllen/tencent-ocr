"""
ComfyUI custom node: Tencent Cloud CI Image Compression

Compresses an image using Tencent Cloud Cloud Infinite (CI) advanced
compression: HEIF, TPG, AVIF or SVG.

The input image is uploaded to COS as a temporary PNG, processed via
Pic-Operations, downloaded and decoded back to a ComfyUI IMAGE tensor.
"""

import os
import io
import json
import uuid

import torch
import numpy as np
from PIL import Image

from dotenv import load_dotenv


# Load .env from the node folder so users can store credentials outside the workflow
_NODE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_PATH = os.path.join(_NODE_DIR, ".env")
if os.path.isfile(_ENV_PATH):
    load_dotenv(_ENV_PATH)


class TencentImageCompressionNode:
    """
    Compresses an image using Tencent Cloud Cloud Infinite (CI) advanced
    compression: HEIF, TPG, AVIF or SVG.

    The input image is uploaded to COS as a temporary PNG, processed via
    Pic-Operations, downloaded and decoded back to a ComfyUI IMAGE tensor.
    """

    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "format": (["HEIF", "TPG", "AVIF", "SVG"], {"default": "HEIF"}),
            },
            "optional": {
                "secret_id": ("STRING", {"multiline": False, "default": ""}),
                "secret_key": ("STRING", {"multiline": False, "default": ""}),
                "region": ("STRING", {"multiline": False, "default": ""}),
                "bucket": ("STRING", {"multiline": False, "default": ""}),
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "compress_image"
    CATEGORY = "Tencent OCR"

    def compress_image(
        self,
        image,
        format,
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

        format_lower = format.lower()
        if format_lower == "tpg":
            raise NotImplementedError(
                "TPG output cannot be decoded back to a ComfyUI IMAGE tensor "
                "because there is no Python TPG decoder. Please choose HEIF, AVIF or SVG."
            )

        ci_format = {
            "heif": "heif",
            "tpg": "tpg",
            "avif": "avif",
            "svg": "svgc",
        }[format_lower]

        # Convert input tensor to PNG bytes.
        input_bytes = self._tensor_to_png_bytes(image)

        # Initialize COS client.
        from qcloud_cos import CosConfig, CosS3Client
        from qcloud_cos.cos_exception import CosServiceError

        config = CosConfig(Region=region, SecretId=secret_id, SecretKey=secret_key)
        client = CosS3Client(config)

        # Temporary keys inside the bucket.
        job_uuid = uuid.uuid4().hex
        temp_key = f"comfyui-temp/compression-input-{job_uuid}.png"
        output_key = f"comfyui-temp/compression-output-{job_uuid}.{format_lower}"

        pic_operations = {
            "is_pic_info": 0,
            "rules": [
                {
                    "fileid": output_key,
                    "rule": f"imageMogr2/format/{ci_format}",
                }
            ],
        }

        try:
            try:
                # Upload the input image first.
                client.put_object(
                    Bucket=bucket,
                    Body=input_bytes,
                    Key=temp_key,
                )

                # Trigger persistent image processing (云上数据处理).
                # This is the reliable way to produce advanced-format outputs.
                headers, data = client.ci_image_process(
                    Bucket=bucket,
                    Key=temp_key,
                    PicOperations=json.dumps(pic_operations),
                )

                process_results = data.get("ProcessResults", {})
                objects = process_results.get("Object", [])
                if not isinstance(objects, list):
                    objects = [objects]

                result_key = output_key
                for obj in objects:
                    if isinstance(obj, dict) and obj.get("Key"):
                        result_key = obj["Key"]
                        break

                # Download the compressed result.
                response = client.get_object(Bucket=bucket, Key=result_key)
                compressed_bytes = response["Body"].get_raw_stream().read()
            except CosServiceError as exc:
                if exc.get_error_code() == "NoProcessAuthority":
                    raise RuntimeError(
                        f"Tencent CI advanced compression ({format}) is not enabled. "
                        f"Please open the {format} compression switch in the "
                        f"Cloud Infinite console: "
                        f"Bucket -> Data Processing -> Image Processing -> "
                        f"Advanced Compression. Original error: {exc}"
                    ) from exc
                raise
        finally:
            # Best-effort cleanup of temporary objects.
            for key in (temp_key, output_key):
                try:
                    client.delete_object(Bucket=bucket, Key=key)
                except Exception:
                    pass

        if not compressed_bytes:
            raise RuntimeError("Tencent CI returned empty compressed image bytes.")

        # Decode the compressed bytes back to an IMAGE tensor.
        output_tensor = self._compressed_bytes_to_tensor(compressed_bytes, format_lower)
        return (output_tensor,)

    def _tensor_to_png_bytes(self, image):
        # image: [B, H, W, C] float32 0-1
        img_array = image[0].cpu().numpy()
        img_array = np.clip(img_array * 255.0, 0, 255).astype(np.uint8)
        pil_img = Image.fromarray(img_array)
        buffer = io.BytesIO()
        pil_img.save(buffer, format="PNG")
        return buffer.getvalue()

    def _compressed_bytes_to_tensor(self, image_bytes, format_lower):
        buffer = io.BytesIO(image_bytes)

        if format_lower == "heif":
            try:
                from pillow_heif import register_heif_opener

                register_heif_opener()
            except ImportError as exc:
                raise ImportError(
                    "HEIF decoding requires 'pillow-heif'. "
                    "Install it with: pip install pillow-heif"
                ) from exc

        elif format_lower == "avif":
            try:
                import pillow_avif  # noqa: F401
            except ImportError as exc:
                raise ImportError(
                    "AVIF decoding requires 'pillow-avif-plugin'. "
                    "Install it with: pip install pillow-avif-plugin"
                ) from exc

        elif format_lower == "svg":
            try:
                import cairosvg
            except ImportError as exc:
                raise ImportError(
                    "SVG decoding requires 'cairosvg'. "
                    "Install it with: pip install cairosvg"
                ) from exc
            png_bytes = cairosvg.svg2png(bytestring=image_bytes)
            buffer = io.BytesIO(png_bytes)

        pil_img = Image.open(buffer)
        pil_img = pil_img.convert("RGB")
        img_array = np.array(pil_img).astype(np.float32) / 255.0
        return torch.from_numpy(img_array).unsqueeze(0)


NODE_CLASS_MAPPINGS = {
    "TencentImageCompressionNode": TencentImageCompressionNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "TencentImageCompressionNode": "Tencent Image Compression",
}
