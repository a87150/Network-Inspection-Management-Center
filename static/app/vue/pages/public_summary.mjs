/* 访客汇总页：只有聚合数字和台账入口，没有任何权限控件。
   一份 bootstrap JSON 渲染整页。 */

export default {
    delimiters: ['[[', ']]'],
    props: {
        page: {type: Object, default: () => ({})},
        inventories: {type: Array, default: () => []},
        ledger_link_label: {type: String, default: ''},
    },
    template: `
    <div>
        <h1>[[ page.title ]]</h1>
        <p class="text-muted">[[ page.eyebrow ]]</p>
        <div v-if="inventories.length" class="row g-3">
            <div v-for="inventory in inventories" :key="inventory.title" class="col-sm-6 col-lg-4">
                <section class="card surface-card p-4 h-100">
                    <h2 class="h4">[[ inventory.title ]]</h2>
                    <p class="fs-3">[[ inventory.total ]]</p>
                    <a :href="inventory.url">[[ ledger_link_label ]]</a>
                </section>
            </div>
        </div>
    </div>`,
};
