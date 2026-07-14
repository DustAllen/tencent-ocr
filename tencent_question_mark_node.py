"""
ComfyUI custom node: Tencent Cloud OCR Question Mark Agent

Submits an exam paper image to Tencent Cloud OCR QuestionMarkAgent,
polls for the correction result, and visualizes the marking on the
original image.

Outputs:
  - image: the annotated paper as a ComfyUI IMAGE tensor
  - result_json: the full correction result as a JSON string
"""

import os
import io
import time
import json
import base64

import torch
import numpy as np
from PIL import Image, ImageDraw, ImageFont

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


class TencentQuestionMarkNode:
    """
    Calls Tencent Cloud OCR QuestionMarkAgent to correct an exam paper image
    and draws question / answer bounding boxes on the input image.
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
                "output_knowledge_points": ("BOOLEAN", {"default": False}),
                "output_true_answer": ("BOOLEAN", {"default": False}),
                "enable_step_correction": ("BOOLEAN", {"default": False}),
                "poll_interval": ("INT", {"default": 3, "min": 1, "max": 60}),
                "max_polls": ("INT", {"default": 60, "min": 1, "max": 300}),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "result_json")
    FUNCTION = "mark_questions"
    CATEGORY = "Tencent OCR"

    def mark_questions(
        self,
        image: torch.Tensor,
        output_knowledge_points: bool = False,
        output_true_answer: bool = False,
        enable_step_correction: bool = False,
        poll_interval: int = 3,
        max_polls: int = 60,
    ):
        # Load credentials from .env.
        secret_id = os.getenv("TENCENT_SECRET_ID")
        secret_key = os.getenv("TENCENT_SECRET_KEY")
        region = os.getenv("TENCENT_REGION", "ap-guangzhou")

        if not secret_id or not secret_key:
            raise ValueError(
                "Missing Tencent Cloud credentials. Please set TENCENT_SECRET_ID "
                "and TENCENT_SECRET_KEY in .env."
            )

        if image.ndim != 4:
            raise ValueError(f"Expected 4D image tensor (B,H,W,C), got {image.ndim}D")

        # Process the first image in the batch.
        img_tensor = image[0]
        img_np = (img_tensor.cpu().numpy() * 255.0).clip(0, 255).astype(np.uint8)

        if img_np.shape[-1] == 4:
            pil_img = Image.fromarray(img_np, mode="RGBA").convert("RGB")
        elif img_np.shape[-1] == 3:
            pil_img = Image.fromarray(img_np, mode="RGB")
        else:
            raise ValueError(f"Unsupported channel count: {img_np.shape[-1]}")

        # Encode image to base64 PNG/JPEG.
        buffer = io.BytesIO()
        pil_img.save(buffer, format="PNG", compress_level=3)
        image_base64 = base64.b64encode(buffer.getvalue()).decode("utf-8")

        # Build OCR client.
        cred = credential.Credential(secret_id, secret_key)
        http_profile = HttpProfile()
        http_profile.endpoint = "ocr.tencentcloudapi.com"
        client_profile = ClientProfile()
        client_profile.httpProfile = http_profile
        client = ocr_client.OcrClient(cred, region, client_profile)

        # Build submit request.
        submit_req = models.SubmitQuestionMarkAgentJobRequest()
        submit_req.ImageBase64 = image_base64

        question_config = {}
        if output_knowledge_points:
            question_config["KnowledgePoints"] = True
        if output_true_answer:
            question_config["TrueAnswer"] = True
        if enable_step_correction:
            question_config["StepCorrection"] = True
        if question_config:
            submit_req.QuestionConfigMap = json.dumps(
                question_config, ensure_ascii=False
            )

        try:
            submit_resp = client.SubmitQuestionMarkAgentJob(submit_req)
        except TencentCloudSDKException as e:
            raise RuntimeError(f"Tencent Cloud OCR API error: {e}")

        job_id = submit_resp.JobId
        if not job_id:
            raise RuntimeError("API returned no JobId")

        print(f"[TencentQuestionMarkNode] Submitted job: {job_id}")

        # Poll for result.
        result = self._poll_result(
            client=client,
            job_id=job_id,
            poll_interval=poll_interval,
            max_polls=max_polls,
        )

        # Serialize result to JSON.
        result_json = json.dumps(result, ensure_ascii=False, indent=2)

        # Draw annotations on the image.
        annotated_img = self._draw_annotations(pil_img, result)
        annotated_np = np.array(annotated_img).astype(np.float32) / 255.0
        output_tensor = torch.from_numpy(annotated_np).unsqueeze(0)

        return (output_tensor, result_json)

    def _poll_result(
        self,
        client: ocr_client.OcrClient,
        job_id: str,
        poll_interval: int,
        max_polls: int,
    ) -> dict:
        query_req = models.DescribeQuestionMarkAgentJobRequest()
        query_req.JobId = job_id

        for attempt in range(max_polls):
            try:
                query_resp = client.DescribeQuestionMarkAgentJob(query_req)
            except TencentCloudSDKException as e:
                raise RuntimeError(f"Tencent Cloud OCR API error: {e}")

            status = query_resp.JobStatus or ""
            print(
                f"[TencentQuestionMarkNode] Job {job_id} status: {status} "
                f"(poll {attempt + 1}/{max_polls})"
            )

            if status == "DONE":
                return self._response_to_dict(query_resp)
            if status == "FAIL":
                raise RuntimeError(
                    f"Question mark job failed: {query_resp.ErrorCode} - "
                    f"{query_resp.ErrorMessage}"
                )

            time.sleep(poll_interval)

        raise RuntimeError(
            f"Question mark job did not complete in time. Last status: {status}"
        )

    def _response_to_dict(self, resp) -> dict:
        """Convert DescribeQuestionMarkAgentJobResponse to a plain dict."""
        return {
            "ErrorCode": resp.ErrorCode,
            "ErrorMessage": resp.ErrorMessage,
            "JobStatus": resp.JobStatus,
            "Angle": resp.Angle,
            "MarkInfos": self._mark_infos_to_list(resp.MarkInfos),
            "RequestId": resp.RequestId,
        }

    def _mark_infos_to_list(self, mark_infos) -> list:
        if not mark_infos:
            return []
        result = []
        for info in mark_infos:
            result.append(self._mark_info_to_dict(info))
        return result

    def _mark_info_to_dict(self, info) -> dict:
        return {
            "MarkItemTitle": info.MarkItemTitle,
            "QuestionPositions": info.QuestionPositions,
            "QuestionType": info.QuestionType,
            "Subject": info.Subject,
            "RightAnswer": info.RightAnswer,
            "AnswerInfos": [
                {
                    "HandwriteInfo": ai.HandwriteInfo,
                    "IsCorrect": ai.IsCorrect,
                    "HandwriteInfoPositions": ai.HandwriteInfoPositions,
                    "AnswerAnalysis": ai.AnswerAnalysis,
                    "RightAnswer": ai.RightAnswer,
                    "KnowledgePoints": ai.KnowledgePoints,
                }
                for ai in (info.AnswerInfos or [])
            ],
            "MarkInfos": self._mark_infos_to_list(info.MarkInfos),
        }

    def _draw_annotations(self, pil_img: Image.Image, result: dict) -> Image.Image:
        """Draw question and answer bounding boxes on the image."""
        img = pil_img.copy()
        draw = ImageDraw.Draw(img)

        try:
            font = ImageFont.truetype("arial.ttf", size=20)
        except Exception:
            font = ImageFont.load_default()

        mark_infos = result.get("MarkInfos") or []
        self._draw_mark_infos(draw, mark_infos, font)

        return img

    def _draw_mark_infos(self, draw, mark_infos, font):
        for info in mark_infos:
            # Draw question bounding box in blue.
            q_positions = info.get("QuestionPositions") or []
            if q_positions and len(q_positions) >= 8:
                self._draw_quad(draw, q_positions, outline=(0, 120, 255), width=2)

            # Draw each answer area.
            for answer in info.get("AnswerInfos") or []:
                positions = answer.get("HandwriteInfoPositions") or []
                if not positions or len(positions) < 8:
                    continue

                is_correct = answer.get("IsCorrect")
                color = (0, 200, 0) if is_correct else (255, 0, 0)
                self._draw_quad(draw, positions, outline=color, width=3)

                # Draw a small label near the top-left corner.
                label = "OK" if is_correct else "X"
                x, y = positions[0], positions[1]
                draw.text(
                    (x + 4, y + 4),
                    label,
                    fill=color,
                    font=font,
                )

            # Recurse into nested sub-questions.
            self._draw_mark_infos(draw, info.get("MarkInfos") or [], font)

    def _draw_quad(
        self,
        draw: ImageDraw.ImageDraw,
        positions: list,
        outline: tuple,
        width: int = 2,
    ):
        """Draw a quadrilateral from 8-value positions [x1,y1,x2,y2,x3,y3,x4,y4]."""
        pts = [(positions[i], positions[i + 1]) for i in range(0, 8, 2)]
        draw.line(pts + [pts[0]], fill=outline, width=width)


NODE_CLASS_MAPPINGS = {
    "TencentQuestionMarkNode": TencentQuestionMarkNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "TencentQuestionMarkNode": "Tencent Question Mark Agent",
}
