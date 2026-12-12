# BatchRename — fnOS 批量重命名工具

> 本文档是完整的实现规格说明，供 Agent 直接读取并按阶段实施。

- **应用英文名 / appname**：`BatchRename`（fpk manifest 中的 appname）

---

## 1. 项目概述

为 fnOS（飞牛OS，基于 Debian 12 定制的 NAS 系统）开发一个 Web 应用，功能：

1. **批量重命名** 类似 PowerToys 中的 PowerRename ，对文件名的目标部分执行搜索和替换
2. **正则表达式** 对多个文件执行正则表达式重命名
3. **预览** 在完成批量重命名之前，在预览窗口中检查预期重命名结果
4. **撤回** 完成后撤消重命名操作
5. **历史** 可查看文件重命名历史，防止错改丢失
6. 最终打包为 fnOS 的 `.fpk` 应用包，通过应用中心分发

参考项目（架构范本）：`https://github.com/Huelse/HashFile`（app/server/server.py）
— 该项目证明了 fnOS 应用可用「纯 Python 标准库 + subprocess」模式运行。

飞牛OS官方文档索引[llms.txt](https://developer.fnnas.com/llms.txt)
