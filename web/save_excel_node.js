import { app } from "../../scripts/app.js";

app.registerExtension({
  name: "ComfyUI.TencentOCR.SaveExcel",

  async beforeRegisterNodeDef(nodeType, nodeData, app) {
    if (nodeData.name !== "SaveExcelNode") return;

    const onExecuted = nodeType.prototype.onExecuted;
    nodeType.prototype.onExecuted = function (message) {
      onExecuted?.apply(this, arguments);

      // Use the standard ComfyUI Save Image UI key.
      const items = message?.images;
      if (!items || !items.length) return;

      // 清理上次执行留下的显示 widgets
      if (this._excelWidgets) {
        for (const w of this._excelWidgets) {
          this.removeWidget(w);
        }
      }
      this._excelWidgets = [];

      const item = items[0];
      const filename = item.filename || "";
      const subfolder = item.subfolder || "";
      const type = item.type || "output";

      // Build the same view URL the ComfyUI frontend uses for Save Image.
      const baseUrl = (app.api?.apiURL || "") + "/view";
      const url =
        baseUrl +
        `?filename=${encodeURIComponent(filename)}` +
        `&subfolder=${encodeURIComponent(subfolder)}` +
        `&type=${encodeURIComponent(type)}`;

      const addReadOnlyText = (name, value) => {
        if (value == null || value === "") return;
        const widget = this.addWidget("text", name, value, () => {}, {
          multiline: true,
        });
        widget.disabled = true;
        this._excelWidgets.push(widget);
      };

      addReadOnlyText("filename", filename);
      if (subfolder) addReadOnlyText("subfolder", subfolder);

      const openBtn = this.addWidget("button", "Open Excel", "Open", () => {
        window.open(url, "_blank");
      });
      this._excelWidgets.push(openBtn);

      this.setSize(this.computeSize());
    };
  },
});
