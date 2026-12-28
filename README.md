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

## 2. 安装与使用

要求 fnOS 1.2.0401 或以上版本。应用直接使用系统自带的 `/usr/bin/python3`，无需从应用中心另装 Python。通过应用中心手动安装 `BatchRename.fpk`。点击「选择目录」，在飞牛官方弹窗中选择文件夹并确认授权。独立浏览器需允许本站弹出授权窗口。授权成功后自动预览，无需重启。首次使用建议选择测试目录。

从桌面打开批量重命名，选择目录，输入搜索及替换内容。检查预览后点击「应用」。默认不递归，选中「包含子文件夹中的项目」后会遍历可读子目录。文件夹改名会改变其中所有项目的路径。应用成功后规则自动清空，可立即撤回，也可从「历史记录」展开自己的批次撤回。应用或撤回执行期间对应按钮会显示加载状态并禁用，避免重复提交。

目录栏和搜索内容右侧的下拉菜单分别列出最近成功应用的 10 个目录和 10 条非空搜索内容，重复使用会置顶。可在目录下拉菜单中选择「选择授权目录…」授权其他目录。历史记录按重命名、目录和搜索内容分类，可搜索、逐条删除，点击目录或搜索内容即可复用。删除批次不会修改文件，但会失去该批次的撤回能力。三类记录独立删除。展开重命名批次时才加载明细，每次最多加载 100 项。

- 正则使用 Python `re`。例如仅作用于文件名时，搜索 `^IMG_(\d+)$`，替换为 `旅行_$1`，可将 `IMG_001.jpg` 改为 `旅行_001.jpg`。支持 `$1` 至 `$99`、`$&` 和 `$$`。关闭正则时按字面替换。
- 留空搜索内容可单独使用大小写转换或序号。序号从 1 开始，按预览遍历顺序分配。仅扩展名模式不匹配文件夹和无扩展名的文件。
- 冲突项会标红并阻止整批应用。调整规则或取消勾选后会重新计算。跳过符号链接、特殊文件与非 UTF-8 名称。
- 预览计算限时 20 秒，预览数据（含内部文件标识）上限为 16 MiB。过长的目标名称会截断显示，无法应用。处理大目录时建议分目录操作，避免同时在其他应用移动或修改这些文件。

## 3. 实现与验证

后端只使用 Python 标准库和 Linux 系统接口。前端位于 `app/www`，服务位于 `app/server`。服务只监听统一网关 Unix Socket，使用 `X-Trim-Userid` 区分用户。前端随包提供 `@trimjs/web-app`（版本见 `package.json`），宿主内调用 `pickUserFile`，独立浏览器通过 `openAppAuth` 和同源回调完成授权。SDK 不可用时，内置目录浏览器列出已有授权。

后端按当前 UID 调用 [用户个人授权接口](https://developer.fnnas.com/api/authorization/user-access/) 查询目录，并兼容管理员配置的 `TRIM_DATA_ACCESSIBLE_PATHS`。应用和撤回时均重新校验授权范围，再通过 [用户 ACL 接口](https://developer.fnnas.com/api/authorization/file-acl) 检查权限。历史按 UID 隔离，存放在 `TRIM_PKGVAR/history.db`。1.0.0 使用 `rename_batch` 和 `recent_item` 表，不迁移旧表中的记录。

预览在单次扫描内复用已查询的目录权限，合并同级目录的权限请求。应用和撤回时独立复核权限。执行前重新生成预览并比对摘要。使用同目录临时名称和 Linux renameat2 的 RENAME_NOREPLACE 支持互换名称并防止覆盖。运行时错误会尝试逆序回滚。批量操作不具备断电原子性。如遇强制中断，重启后请查看「需人工检查」批次中的原名、新名和临时名称，核对实际文件后再继续。历史记录不备份文件内容。批次状态先独立提交，最近使用记录写入失败会记入应用日志，不影响该批次撤回。

在 Linux 项目根目录执行以下命令。

```sh
python3 -B -m unittest discover -s tests -v
node --check app/www/app.js
node --test tests/frontend.test.mjs
fnpack build
```

生成的本地测试包未经开发者签名。上架前还需在 fnOS 真机验证目录授权、不同用户的权限隔离、重启后撤回，并按[飞牛应用签名流程](https://developer.fnnas.com/docs/quick-started/app-signing)完成发布准备。

## 4. 维护飞牛前端 SDK

`app/www/vendor/trim-web-app.js` 随仓库和安装包分发。常规打包与 NAS 运行均无需安装 npm 依赖。仅在维护 SDK 时使用 Node.js 和 npm。

升级到 npm 的 latest 版本并同步到前端：

```sh
npm run upgrade-sdk
```

指定版本时，先精确安装，再同步。以 0.7.0 为例：

```sh
npm install --ignore-scripts --save-dev --save-exact @trimjs/web-app@0.7.0
npm run sync-sdk
```

从锁文件恢复依赖并检查仓库中的 SDK 是否一致：

```sh
npm ci --ignore-scripts
npm run check-sdk
```

升级后验证目录授权、独立浏览器回调和文件管理器快捷入口，重新执行 `fnpack build`。将 `package.json`、`package-lock.json` 和生成的 `app/www/vendor/trim-web-app.js` 一起提交。
