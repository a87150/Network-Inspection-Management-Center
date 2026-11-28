/* 记录类列表页（巡检记录 / 错误记录 / 门禁记录 / PC 日志 / PC 错误 / 任务运行）：
   整表复用 workspace-table。

   这些页面的工具栏一直是服务端渲染的（`common/table_workspace.html`，筛选、列选择、导出
   都在里面），组件自己那套会与之重复，所以 showToolbar 默认关掉。其余能力——排序、
   翻页、列宽拖拽、详情链接——都跟着组件走。 */
import WorkspaceTable from '../components/workspace_table.mjs';

export default {
    ...WorkspaceTable,
    delimiters: ['[[', ']]'],
    props: {
        ...WorkspaceTable.props,
        showToolbar: {type: Boolean, default: false},
    },
};
