# 第三方声明

仓库的 MIT 许可证覆盖本项目拥有的代码和文档，但不会替代、扩展或覆盖与本项目一起使用的第三方包、
模型、服务或其他材料的许可证。

`pyproject.toml` 和 `uv.lock` 中的 Python 依赖元数据，以及 React 工作区的 `package.json`
和 `package-lock.json`，共同构成特定版本的权威依赖清单。重要许可条款包括：

## PyMuPDF

PyMuPDF 上游同时提供 GNU AGPL 和商业许可选项。适用条款和许可联系方式见上游
[许可证与版权信息](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。

## MinerU

MinerU 是本项目必需的安装依赖。其上游许可证以 Apache License 2.0 为基础，并包含额外条款。
使用或再发行前，请阅读官方 [MinerU 许可证](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md)。

## LangGraph

本地 Agent 使用 LangGraph 实现同步轮次图。LangGraph 及其直接运行时包使用 MIT 许可证发行。
请查看包元数据，以确认 `uv.lock` 解析出的精确版本。

## React 工作区

正式本地研究工作区使用 React、React DOM、TanStack Query、TanStack Virtual、Zustand、
React Router、React Markdown、remark-gfm、Lucide React 和 Vite。这些包各自保留其上游许可证。精确解析的包图见
`pageindex_agent/ui/history_component_frontend/package-lock.json`。再发行前端时，应审查每个包随附的许可证元数据。

## Streamlit 兼容依赖

Streamlit 仍保留在 Python 环境中，用于旧版兼容界面；它不是由 `8501` 端口提供的正式 React 工作区。
Streamlit 使用 Apache License 2.0 发行。请查看包元数据，以确认 `uv.lock` 解析出的精确版本。

## 使用者责任

第三方许可证可能根据再发行、商业使用、网络服务、修改或其他部署细节施加义务。下游用户和发行方必须独立审查
其使用的版本，并确定哪些许可条款适用于自身用例。本声明仅供参考，不构成法律建议。
