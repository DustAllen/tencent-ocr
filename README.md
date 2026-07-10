# ComfyUI Tencent OCR Table to Excel (V3)

ComfyUI custom nodes for Tencent Cloud OCR **RecognizeTableAccurateOCR (V3)**.  
Recognizes tables in an image and saves the result as an `.xlsx` file.

The workflow is split into two nodes, matching ComfyUI's design pattern (process + save):

- **Tencent OCR Table to Excel (V3)** — performs OCR and outputs raw Excel bytes
- **Save Excel** — saves Excel bytes to disk with auto-incrementing filename

## Features

- Accepts ComfyUI `IMAGE` input
- Calls Tencent Cloud `RecognizeTableAccurateOCR`
- Returns Excel data as `EXCEL_DATA` (raw bytes) + `request_id`
- `Save Excel` node supports configurable folder and filename prefix
- Auto-increments filename like ComfyUI Save Image: `excel_00001.xlsx`, `excel_00002.xlsx`, ...
- Reads credentials from a local `.env` file (optional)
- Validates the returned Excel magic number (`PK`)

## Installation

1. Copy this folder into your `ComfyUI/custom_nodes/` directory:

   ```bash
   git clone <repo-url> ComfyUI/custom_nodes/comfyui-tencent-ocr-table
   ```

2. Install dependencies:

   ```bash
   cd ComfyUI/custom_nodes/comfyui-tencent-ocr-table
   pip install -r requirements.txt
   ```

3. (Optional) Configure credentials via `.env`:

   ```bash
   cp .env.example .env
   # Edit .env with your real TENCENT_SECRET_ID and TENCENT_SECRET_KEY
   ```

4. Restart ComfyUI.

## Workflow

```
[Load Image] ──IMAGE──> [Tencent OCR Table to Excel (V3)] ──EXCEL_DATA──> [Save Excel] ──STRING──> [Show Text / Preview]
                                    │
                                    └──STRING(request_id)
```

## Nodes

### Tencent OCR Table to Excel (V3)

| Input | Type | Description |
|-------|------|-------------|
| `image` | `IMAGE` | Input image containing tables |
| `secret_id` | `STRING` | Tencent Cloud SecretId (optional if set in `.env`) |
| `secret_key` | `STRING` | Tencent Cloud SecretKey (optional if set in `.env`) |
| `region` | `STRING` | API region (optional if set in `.env`, default `ap-guangzhou`) |
| `use_new_model` | `BOOLEAN` | Use new model for complex tables |

| Output | Type | Description |
|--------|------|-------------|
| `excel_data` | `EXCEL_DATA` | Raw Excel file bytes |
| `request_id` | `STRING` | Tencent Cloud API request ID |

### Save Excel

| Input | Type | Description |
|-------|------|-------------|
| `excel_data` | `EXCEL_DATA` | Raw Excel bytes from the OCR node |
| `save_folder` | `STRING` | Folder where the Excel file will be saved |
| `filename_prefix` | `STRING` | Filename prefix, e.g. `excel` |

| Output | Type | Description |
|--------|------|-------------|
| `excel_path` | `STRING` | Absolute path to the saved `.xlsx` file |

Saved filenames follow the pattern:

```text
{save_folder}/{filename_prefix}_{00001..}.xlsx
```

Example:

```text
output/excel_00001.xlsx
output/excel_00002.xlsx
```

## Notes

- Only the first image in a batch is processed.
- Make sure your Tencent Cloud account has access to the OCR service and the `RecognizeTableAccurateOCR` API.
- If you want to share a workflow without exposing credentials, leave the node inputs empty and store credentials in `.env`.
