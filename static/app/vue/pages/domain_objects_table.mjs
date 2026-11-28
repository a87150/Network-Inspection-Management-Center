/* 域控页三张表（账户/计算机/分组）：整表复用 workspace-table。
   工具栏由页面上的服务端模板渲染（三表共用一套筛选/导出），所以 showToolbar 关掉；
   其余能力——列显隐、勾选、导出所选、详情弹窗——都跟着组件走。 */
import WorkspaceTable from '../components/workspace_table.mjs';

export default {
    ...WorkspaceTable,
    delimiters: ['[[', ']]'],
    props: {
        ...WorkspaceTable.props,
        showToolbar: {type: Boolean, default: false},
        label: {type: String, default: '域对象'},
        emptyTitle: {type: String, default: '暂无域对象'},
    },
};
