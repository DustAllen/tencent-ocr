"""
ComfyUI custom nodes: Tencent Cloud OCR Table Recognition V3

Provides two nodes:
  1. TencentOCRTableNode  - recognizes tables from an image and outputs Excel bytes
  2. SaveExcelNode        - saves Excel bytes to disk with auto-incrementing filename
"""

import os
import io
import base64
import re
import datetime

import folder_paths
import torch
import numpy as np
from PIL import Image

from dotenv import load_dotenv

from tencentcloud.common import credential
from tencentcloud.common.profile.client_profile import ClientProfile
from tencentcloud.common.profile.http_profile import HttpProfile
from tencentcloud.common.exception.tencent_cloud_sdk_exception import (
    TencentCloudSDKException,
)
from tencentcloud.ocr.v20181119 import ocr_client, models


# Load .env from the node folder so users can store credentials outside the workflow
_NODE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_PATH = os.path.join(_NODE_DIR, ".env")
if os.path.isfile(_ENV_PATH):
    load_dotenv(_ENV_PATH)


class TencentOCRTableNode:
    """
    Calls Tencent Cloud RecognizeTableAccurateOCR (V3) and returns the Excel
    file as raw bytes (EXCEL_DATA) together with the API request id.
    """

    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
            },
            "optional": {
                "secret_id": ("STRING", {"multiline": False, "default": ""}),
                "secret_key": ("STRING", {"multiline": False, "default": ""}),
                "region": ("STRING", {"multiline": False, "default": ""}),
                "use_new_model": ("BOOLEAN", {"default": False}),
            },
        }

    RETURN_TYPES = ("EXCEL_DATA", "STRING")
    RETURN_NAMES = ("excel_data", "request_id")
    FUNCTION = "recognize_table"
    CATEGORY = "Tencent OCR"

    def recognize_table(
        self,
        image: torch.Tensor,
        secret_id: str = "",
        secret_key: str = "",
        region: str = "",
        use_new_model: bool = False,
    ):
        # Fall back to .env credentials if inputs are empty
        secret_id = secret_id.strip() or os.getenv("TENCENT_SECRET_ID", "")
        secret_key = secret_key.strip() or os.getenv("TENCENT_SECRET_KEY", "")
        region = region.strip() or os.getenv("TENCENT_REGION", "ap-guangzhou")

        if not secret_id or not secret_key:
            raise ValueError(
                "Tencent Cloud SecretId/SecretKey are required. "
                "Either fill them in the node or put them in the .env file."
            )

        # ComfyUI IMAGE is (B, H, W, C) float tensor in [0, 1]
        if image.ndim != 4:
            raise ValueError(f"Expected 4D image tensor (B,H,W,C), got {image.ndim}D")

        # Process the first image in the batch
        img_tensor = image[0]
        img_np = (img_tensor.cpu().numpy() * 255.0).clip(0, 255).astype(np.uint8)

        # Handle RGB/RGBA
        if img_np.shape[-1] == 4:
            pil_img = Image.fromarray(img_np, mode="RGBA").convert("RGB")
        elif img_np.shape[-1] == 3:
            pil_img = Image.fromarray(img_np, mode="RGB")
        else:
            raise ValueError(f"Unsupported channel count: {img_np.shape[-1]}")

        # Encode image to base64 PNG
        buffer = io.BytesIO()
        pil_img.save(buffer, format="PNG", compress_level=3)
        image_base64 = base64.b64encode(buffer.getvalue()).decode("utf-8")

        # Build Tencent Cloud OCR client
        cred = credential.Credential(secret_id, secret_key)
        http_profile = HttpProfile()
        http_profile.endpoint = "ocr.tencentcloudapi.com"
        client_profile = ClientProfile()
        client_profile.httpProfile = http_profile
        client = ocr_client.OcrClient(cred, region, client_profile)

        req = models.RecognizeTableAccurateOCRRequest()
        req.ImageBase64 = image_base64
        if use_new_model:
            # Newer SDK versions expose this flag; wrap in try/except for safety
            try:
                req.UseNewModel = use_new_model
            except AttributeError:
                pass

        try:
            resp = client.RecognizeTableAccurateOCR(req)
        except TencentCloudSDKException as e:
            raise RuntimeError(f"Tencent Cloud OCR API error: {e}")

        if not resp.Data:
            raise RuntimeError("API returned no Excel data")

        excel_buffer = base64.b64decode(resp.Data)

        # Validate xlsx magic number (PK)
        if len(excel_buffer) < 4 or excel_buffer[:2] != b"PK":
            raise RuntimeError(
                f"Invalid Excel data returned (size={len(excel_buffer)} bytes)"
            )

        print(f"[TencentOCRTableNode] Table recognized, RequestId: {resp.RequestId or 'N/A'}")
        print(f"[TencentOCRTableNode] Excel data size: {len(excel_buffer)} bytes")

        return (excel_buffer, resp.RequestId or "")


class SaveExcelNode:
    """
    Saves EXCEL_DATA bytes to ComfyUI's output folder.
    Supports dynamic filename prefixes such as %date:yyyy-MM-dd% or
    %Empty Latent Image.width%, and returns the standard Save Image UI result.
    """

    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "excel_data": ("EXCEL_DATA", {"forceInput": True}),
                "filename_prefix": ("STRING", {
                    "multiline": False,
                    "default": "ComfyUI",
                    "tooltip": "The prefix for the file to save. This may include formatting information such as %date:yyyy-MM-dd% or %Empty Latent Image.width% to include values from nodes.",
                }),
            },
            "optional": {
                "save_folder": ("STRING", {"multiline": False, "default": ""}),
            },
            "hidden": {
                "prompt": "PROMPT",
                "extra_pnginfo": "EXTRA_PNGINFO",
            },
        }

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "save_excel"
    OUTPUT_NODE = True
    CATEGORY = "Tencent OCR"

    def save_excel(
        self,
        excel_data: bytes,
        filename_prefix: str,
        save_folder: str = "",
        prompt=None,
        extra_pnginfo=None,
    ):
        if not isinstance(excel_data, bytes):
            raise TypeError(f"excel_data must be bytes, got {type(excel_data)}")

        if len(excel_data) < 4 or excel_data[:2] != b"PK":
            raise ValueError(
                f"Invalid Excel data (size={len(excel_data)} bytes, header={excel_data[:4]!r})"
            )

        output_dir = self.output_dir
        if save_folder.strip():
            if os.path.isabs(save_folder):
                output_dir = os.path.abspath(save_folder)
            else:
                output_dir = os.path.abspath(os.path.join(output_dir, save_folder))

        # Resolve dynamic placeholders (%date:...%, %Node.input%, %year%, etc.)
        filename_prefix = self._resolve_filename_prefix(filename_prefix, prompt)

        # Use ComfyUI's standard helper for subfolder, filename and counter.
        full_output_folder, filename, counter, subfolder, filename_prefix = (
            folder_paths.get_save_image_path(filename_prefix, output_dir)
        )

        os.makedirs(full_output_folder, exist_ok=True)

        output_filename = f"{filename}_{counter:05d}.xlsx"
        abs_output_path = os.path.join(full_output_folder, output_filename)

        with open(abs_output_path, "wb") as f:
            f.write(excel_data)

        print(f"[SaveExcelNode] Excel saved to: {abs_output_path}")
        print(f"[SaveExcelNode] File size: {len(excel_data)} bytes")

        # Standard ComfyUI Save Image UI format so the frontend builds the
        # correct /api/view or /view URL automatically.
        return {
            "ui": {
                "images": [
                    {
                        "filename": output_filename,
                        "subfolder": subfolder,
                        "type": "output",
                    }
                ]
            },
            "result": (),
        }

    def _resolve_filename_prefix(self, prefix: str, prompt) -> str:
        """Replace %date:fmt%, %Node.input% and basic time placeholders."""
        if not prefix or "%" not in prefix:
            return prefix

        prompt = prompt or {}
        now = datetime.datetime.now()

        # Build display-name -> class_type mapping so users can refer to nodes
        # by their UI title (e.g. "Empty Latent Image") as well as class_type.
        display_to_class = {}
        try:
            import nodes as comfy_nodes
            for class_type, display_name in comfy_nodes.NODE_DISPLAY_NAME_MAPPINGS.items():
                display_to_class.setdefault(display_name, set()).add(class_type)
        except Exception:
            pass

        # %date:format% -> current datetime formatted with strftime
        # Also accept common tokens like yyyy, MM, dd for non-Python users.
        def replace_date(match):
            fmt = match.group(1)
            fmt = (
                fmt.replace("yyyy", "%Y")
                .replace("YYYY", "%Y")
                .replace("yy", "%y")
                .replace("MM", "%m")
                .replace("dd", "%d")
                .replace("DD", "%d")
                .replace("HH", "%H")
                .replace("hh", "%I")
                .replace("mm", "%M")
                .replace("ss", "%S")
            )
            try:
                return now.strftime(fmt)
            except Exception:
                return match.group(0)

        prefix = re.sub(r"%date:([^%]+)%", replace_date, prefix)

        # %NodeName.input_name% -> value from prompt inputs
        def replace_node_ref(match):
            ref = match.group(1)
            if "." not in ref:
                return match.group(0)
            node_name, input_name = ref.rsplit(".", 1)

            for node_data in prompt.values():
                if not isinstance(node_data, dict):
                    continue
                class_type = node_data.get("class_type", "")
                inputs = node_data.get("inputs", {})
                if input_name not in inputs:
                    continue
                if class_type == node_name or (
                    node_name in display_to_class
                    and class_type in display_to_class[node_name]
                ):
                    return str(inputs[input_name])

            return match.group(0)

        prefix = re.sub(r"%([^%]+\.[^%]+)%", replace_node_ref, prefix)

        # Basic time placeholders (ComfyUI Save Image compatible)
        prefix = prefix.replace("%year%", str(now.year))
        prefix = prefix.replace("%month%", f"{now.month:02d}")
        prefix = prefix.replace("%day%", f"{now.day:02d}")
        prefix = prefix.replace("%hour%", f"{now.hour:02d}")
        prefix = prefix.replace("%minute%", f"{now.minute:02d}")
        prefix = prefix.replace("%second%", f"{now.second:02d}")

        return prefix


NODE_CLASS_MAPPINGS = {
    "TencentOCRTableNode": TencentOCRTableNode,
    "SaveExcelNode": SaveExcelNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "TencentOCRTableNode": "Tencent OCR Table to Excel (V3)",
    "SaveExcelNode": "Save Excel",
}
