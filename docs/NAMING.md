# 命名规则与依据

## 1. 影视后期素材命名的基本原则

调研到的成熟做法有四个共同点：

1. **固定字段顺序，分隔符一致。** 参考 Frame.io 的素材命名指南和 Blender Studio 的 pipeline 约定，文件名的字段含义和位置应稳定；空格、随意缩写和混用分隔符会让排序、搜索和脚本处理失效。
2. **字段服务于查找和重链接。** 典型的拍摄素材会包含项目、拍摄日期、场景、机位/摄影机、镜号、条号、格式等；后期版本还会包含 `v001` 这类版本号。来源：[Frame.io File Naming](https://workflow.frame.io/guide/file-naming)、[RedShark News](https://www.redsharknews.com/top-tips-for-workflow-management-on-adobe-premiere-pro)。
3. **只记录真实信息。** 镜号、条号、机位来自场记/slate/摄影报告或 ALE 元数据；一个自动摘要工具如果凭空写出 `SC03_SH02_TK01`，会破坏而不是帮助后期检索。
4. **改名要可预期、可回退。** 命名改变会影响剪辑工程的媒体链接，所以批量操作必须有预览、冲突检测、执行日志和回滚，不应直接覆盖同名文件。

## 2. 本工具的字段映射

默认：

```text
{project}_{date}_{scene}-{subject}-{action}_{shot}-{angle}-{movement}_{seq}
```

| 传统素材字段 | 本工具字段 | 来源/说明 |
|---|---|---|
| 项目/剧名 | `project` | 用户指定；默认取素材文件夹名 |
| 拍摄日 | `date` | 仅文件内嵌 `creation_time`（默认）；取不到就省略 |
| 场景描述 | `scene` | 视觉模型根据画面判断 |
| 主体/人物 | `subject` | 视觉模型；只写泛称或外观，不识别真实身份 |
| 动作/状态 | `action` | 视觉模型 |
| 影调 | `tone` | 视觉模型单独给出的明暗/反差/色温/饱和度概括，如“暖黄明亮”“冷灰低饱和”；默认不进文件名，在完成后的 `materials.html` 素材表中独立成列 |
| 景别 | `shot` | 受控词表：大远景/远景/全景/中景/中近景/近景/特写/大特写/微距/无法判断 |
| 机位角度 | `angle` | 平视/仰拍/俯拍/鸟瞰/过肩/主观视角/低机位/高机位/无法判断 |
| 摄影机运动 | `movement` | 固定/横摇/纵摇/横移/跟拍/推镜/拉镜/升降/手持/航拍/变焦/无法判断 |
| 镜号/条号 | `seq` | **不是场记镜号**，只是本批素材按排序分配的四位序号，用于稳定排序和唯一性 |
| 机位/摄影机 | 可选 `{camera}` | 只有文件内嵌相机型号时才可用；不要把它当成多机位机位号 |
| 扩展名/格式 | 原扩展名 | 原样保留大小写 |

因此默认名是“可检索的素材摘要”，而不是假装成完整场记单。对于有场记单的真实剧组，推荐先导入场记/ALE 元数据形成 `SC03_SH02_TK01_CAMA` 之类名字，再用本工具补语义标签或处理没有场记的资料。

## 3. 为什么需要人为选定的约定

- **下划线 vs 连字符**：`_` 分隔宏观字段，`-` 连接字段内部的词，例如 `咖啡馆-女子-推门`。人读和程序拆分都稳定。
- **序号**：四位零填充，文件名自然排序与时间顺序一致。默认用相对路径自然排序；如果素材来源设备的时间可靠，用 `--sort created` / `modified` 更接近拍摄/导入顺序。
- **大小写**：默认保留中文和项目前缀的大小写。影视 pipeline 常要求小写 ASCII；需要时用 `--language en --project yourproject`，模板仍可完全自定义。
- **空字段**：例如没有拍摄日期，输出不会出现 `__` 或 `_-_`，日期字段自动省略。
- **长度与保留字符**：每段词有长度上限，去除 Windows 非法字符和首尾空格/句点，拒绝保留设备名；完整文件名超过 180 字符或 Windows 完整路径达到 260 字符会进入冲突/超限，不执行。
- **不改结构**：只改 basename，保留每个文件原来所在的子目录。代理文件、版本文件不要直接混入原始素材批处理；如果确实要处理，建议单独指定目录/项目信息。

## 4. 参考来源

1. [Frame.io — File Naming](https://workflow.frame.io/guide/file-naming)
2. [Frame.io — Speed Up Your Workflow with Good File Naming Conventions](https://blog.frame.io/2018/10/22/file-naming-conventions/)
3. [RedShark News — Top tips for workflow management on Adobe Premiere Pro](https://www.redsharknews.com/top-tips-for-workflow-management-on-adobe-premiere-pro)
4. [Blender Studio — File Naming](https://studio.blender.org/tools/pipeline/file-and-naming-conventions/file-types)

这些资料是命名原则的依据；具体默认模板、语义字段和序号策略是本工具为“仅凭画面自动识别”这一场景设计的，不代表上述机构官方规范。
