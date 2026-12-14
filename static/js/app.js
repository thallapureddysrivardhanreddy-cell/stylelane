document.addEventListener("DOMContentLoaded", () => {
    // 1. Mobile sidebar drawer
    const sidebar = document.getElementById("rpSidebar");
    const backdrop = document.getElementById("rpSidebarBackdrop");
    const toggleBtn = document.getElementById("rpSidebarToggle");

    function closeSidebar() {
        if (sidebar) sidebar.classList.remove("open");
        if (backdrop) backdrop.classList.remove("show");
    }

    if (toggleBtn && sidebar) {
        toggleBtn.addEventListener("click", () => {
            sidebar.classList.toggle("open");
            if (backdrop) backdrop.classList.toggle("show");
        });
    }
    if (backdrop) {
        backdrop.addEventListener("click", closeSidebar);
    }

    // 2. Dashboard charts initialization
    const dashboardDataEl = document.getElementById("dashboard-chart-data");
    if (dashboardDataEl && typeof Chart !== "undefined") {
        const data = JSON.parse(dashboardDataEl.textContent);
        const trendCanvas = document.getElementById("salesMovementChart");
        if (trendCanvas) {
            new Chart(trendCanvas, {
                type: "bar",
                data: {
                    labels: data.day_labels,
                    datasets: [
                        {
                            type: "line",
                            label: "Sales Revenue ($)",
                            data: data.sales_series,
                            borderColor: "#2563eb",
                            backgroundColor: "rgba(37, 99, 235, 0.14)",
                            tension: 0.35,
                            fill: true,
                            yAxisID: "ySales",
                        },
                        {
                            type: "bar",
                            label: "Stock In (Units)",
                            data: data.stock_in_series,
                            backgroundColor: "rgba(16, 185, 129, 0.78)",
                            borderRadius: 5,
                            yAxisID: "yUnits",
                        },
                        {
                            type: "bar",
                            label: "Stock Out / Sales (Units)",
                            data: data.stock_out_series,
                            backgroundColor: "rgba(245, 158, 11, 0.78)",
                            borderRadius: 5,
                            yAxisID: "yUnits",
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    interaction: { mode: "index", intersect: false },
                    scales: {
                        ySales: {
                            type: "linear",
                            position: "left",
                            beginAtZero: true,
                            ticks: { callback: (v) => "$" + v },
                        },
                        yUnits: {
                            type: "linear",
                            position: "right",
                            beginAtZero: true,
                            grid: { drawOnChartArea: false },
                        },
                    },
                },
            });
        }

        const catCanvas = document.getElementById("categoryValueChart");
        if (catCanvas) {
            new Chart(catCanvas, {
                type: "doughnut",
                data: {
                    labels: data.category_labels,
                    datasets: [
                        {
                            data: data.category_values,
                            backgroundColor: ["#2563eb", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#06b6d4"],
                            borderWidth: 2,
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { position: "bottom" },
                    },
                },
            });
        }
    }

    // 3. Dynamic line items for Sales & Purchase Orders
    document.querySelectorAll("[data-line-container]").forEach((container) => {
        const templateId = container.getAttribute("data-template-id");
        const addBtnSelector = container.getAttribute("data-add-btn");
        const totalSelector = container.getAttribute("data-total-target");
        const template = document.getElementById(templateId);
        const addBtn = document.querySelector(addBtnSelector);

        function recalcTotal() {
            if (!totalSelector) return;
            const target = document.querySelector(totalSelector);
            if (!target) return;
            let sum = 0;
            container.querySelectorAll(".line-item-row").forEach((row) => {
                const select = row.querySelector(".line-product-select");
                const qtyInput = row.querySelector(".line-qty-input");
                const costInput = row.querySelector(".line-cost-input");
                const qty = parseFloat(qtyInput ? qtyInput.value : "0") || 0;
                let price = 0;
                if (costInput) {
                    price = parseFloat(costInput.value) || 0;
                } else if (select && select.selectedOptions[0]) {
                    price = parseFloat(select.selectedOptions[0].getAttribute("data-price") || "0") || 0;
                }
                sum += qty * price;
            });
            target.textContent = "$" + sum.toFixed(2);
        }

        function bindRow(row) {
            const removeBtn = row.querySelector(".remove-line-btn");
            if (removeBtn) {
                removeBtn.addEventListener("click", () => {
                    if (container.querySelectorAll(".line-item-row").length > 1) {
                        row.remove();
                        recalcTotal();
                    }
                });
            }
            const select = row.querySelector(".line-product-select");
            const costInput = row.querySelector(".line-cost-input");
            if (select && costInput) {
                select.addEventListener("change", () => {
                    const opt = select.selectedOptions[0];
                    if (opt && opt.getAttribute("data-cost")) {
                        costInput.value = opt.getAttribute("data-cost");
                    }
                    recalcTotal();
                });
            }
            row.querySelectorAll("input, select").forEach((el) => {
                el.addEventListener("input", recalcTotal);
                el.addEventListener("change", recalcTotal);
            });
        }

        container.querySelectorAll(".line-item-row").forEach(bindRow);
        recalcTotal();

        if (addBtn && template) {
            addBtn.addEventListener("click", () => {
                const clone = template.content.firstElementChild.cloneNode(true);
                container.appendChild(clone);
                bindRow(clone);
                recalcTotal();
            });
        }
    });

    // 4. Generic modal pre-fill helper via data-fill-* attributes
    document.querySelectorAll("[data-modal-fill]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const payload = JSON.parse(btn.getAttribute("data-modal-fill"));
            const modalSelector = btn.getAttribute("data-bs-target");
            const modalEl = document.querySelector(modalSelector);
            if (!modalEl) return;

            Object.entries(payload).forEach(([fieldName, fieldValue]) => {
                const input = modalEl.querySelector(`[name="${fieldName}"]`);
                if (input) {
                    input.value = fieldValue ?? "";
                }
            });

            const titleEl = modalEl.querySelector("[data-modal-title]");
            if (titleEl && btn.getAttribute("data-modal-title-text")) {
                titleEl.textContent = btn.getAttribute("data-modal-title-text");
            }
        });
    });

    // 5. Demo credential quick-fill on login page
    document.querySelectorAll("[data-demo-user]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const userInput = document.getElementById("loginUsername");
            const passInput = document.getElementById("loginPassword");
            if (userInput) userInput.value = btn.getAttribute("data-demo-user");
            if (passInput) passInput.value = btn.getAttribute("data-demo-pass");
        });
    });
});
