(function () {
    "use strict";

    const diagramNodes = Array.from(document.querySelectorAll(".lesson-diagram-node"));
    const diagramDetail = document.querySelector("[data-diagram-detail]");
    if (diagramNodes.length && diagramDetail) {
        const selectDiagramNode = (selected) => {
            diagramNodes.forEach((node) => {
                const active = node === selected;
                node.classList.toggle("selected", active);
                node.setAttribute("aria-pressed", String(active));
            });
            diagramDetail.textContent = `${selected.dataset.label}: ${selected.dataset.description}`;
        };
        diagramNodes.forEach((node) => node.addEventListener("click", () => selectDiagramNode(node)));
        selectDiagramNode(diagramNodes[0]);
    }

    const dataElement = document.getElementById("lesson-visualization-data");
    const section = document.getElementById("lesson-visualization");
    if (!dataElement || !section) return;

    let visualization;
    try {
        visualization = JSON.parse(dataElement.textContent);
    } catch (_error) {
        return;
    }
    if (!visualization || typeof visualization !== "object" || visualization.type === "none") return;

    const title = section.querySelector("[data-visualization-title]");
    const description = section.querySelector("[data-visualization-description]");
    const content = section.querySelector("[data-visualization-content]");
    if (!title || !description || !content) return;

    const element = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    const button = (text) => {
        const node = element("button", text, "visualization-button");
        node.type = "button";
        return node;
    };
    const svg = (tag, attrs) => {
        const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
        Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, String(value)));
        return node;
    };

    function renderWave(config) {
        const frequency = element("input");
        frequency.type = "range";
        frequency.min = "0.1";
        frequency.max = "10";
        frequency.step = "0.1";
        frequency.value = String(config.frequency);
        const amplitude = element("input");
        amplitude.type = "range";
        amplitude.min = "0.1";
        amplitude.max = "5";
        amplitude.step = "0.1";
        amplitude.value = String(config.amplitude);

        const frequencyValue = element("output", "");
        const amplitudeValue = element("output", "");
        const graph = svg("svg", { viewBox: "0 0 720 240", role: "img", "aria-label": "График синусоидальной волны" });
        graph.classList.add("wave-graph");
        graph.append(svg("line", { x1: 0, y1: 120, x2: 720, y2: 120, class: "wave-axis" }));
        const curve = svg("path", { class: "wave-curve", d: "" });
        graph.append(curve);

        const update = () => {
            const f = Number(frequency.value);
            const a = Number(amplitude.value);
            frequencyValue.textContent = f.toFixed(1);
            amplitudeValue.textContent = a.toFixed(1);
            const points = [];
            for (let x = 0; x <= 720; x += 3) {
                const phase = (x / 720) * Math.PI * 2 * f;
                const y = 120 - Math.sin(phase) * a * 18;
                points.push(`${x === 0 ? "M" : "L"}${x} ${y.toFixed(2)}`);
            }
            curve.setAttribute("d", points.join(" "));
        };
        [["Частота", frequency, frequencyValue], ["Амплитуда", amplitude, amplitudeValue]].forEach(([label, input, output]) => {
            const row = element("label", undefined, "visualization-control");
            row.append(element("span", `${label}: `), input, output);
            content.append(row);
            input.addEventListener("input", update);
        });
        content.append(graph);
        update();
    }

    function renderSorting(config) {
        let values = [...config.items];
        const list = element("ol", undefined, "sorting-list");
        const draw = () => {
            list.replaceChildren(...values.map((value) => element("li", value)));
        };
        const sort = button("Сортировать");
        sort.addEventListener("click", () => { values.sort((a, b) => a.localeCompare(b, "ru", { numeric: true })); draw(); });
        const reverse = button("Изменить порядок");
        reverse.addEventListener("click", () => { values.reverse(); draw(); });
        content.append(sort, reverse, list);
        draw();
    }

    function renderGraph(config) {
        const graph = svg("svg", { viewBox: "0 0 640 320", role: "img", "aria-label": "График по точкам" });
        graph.classList.add("data-graph");
        graph.append(svg("line", { x1: 30, y1: 290, x2: 620, y2: 290, class: "graph-axis" }));
        graph.append(svg("line", { x1: 30, y1: 15, x2: 30, y2: 290, class: "graph-axis" }));
        const xs = config.points.map((p) => p.x), ys = config.points.map((p) => p.y);
        const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
        const px = (x) => 35 + ((x - minX) / (maxX - minX || 1)) * 575;
        const py = (y) => 285 - ((y - minY) / (maxY - minY || 1)) * 260;
        graph.append(svg("polyline", { points: config.points.map((p) => `${px(p.x)},${py(p.y)}`).join(" "), class: "data-curve" }));
        config.points.forEach((p) => graph.append(svg("circle", { cx: px(p.x), cy: py(p.y), r: 5, class: "graph-point" })));
        const range = element("input");
        range.type = "range"; range.min = "0"; range.max = String(config.points.length - 1); range.step = "1"; range.value = "0";
        const readout = element("output");
        range.addEventListener("input", () => {
            const point = config.points[Number(range.value)];
            readout.textContent = `x: ${point.x}, y: ${point.y}`;
            graph.querySelectorAll("circle").forEach((node, index) => node.classList.toggle("selected", index === Number(range.value)));
        });
        content.append(graph, element("label", "Выберите точку: "), range, readout);
        range.dispatchEvent(new Event("input"));
    }

    function renderProcess(config) {
        let current = 0;
        const progress = element("p", "");
        const step = element("div", "", "process-step");
        const previous = button("Назад"), next = button("Далее");
        const draw = () => {
            step.textContent = config.steps[current];
            progress.textContent = `Этап ${current + 1} из ${config.steps.length}`;
            previous.disabled = current === 0;
            next.disabled = current === config.steps.length - 1;
        };
        previous.addEventListener("click", () => { current -= 1; draw(); });
        next.addEventListener("click", () => { current += 1; draw(); });
        content.append(progress, step, previous, next);
        draw();
    }

    function renderComparison(config) {
        const select = element("select");
        config.comparisons.forEach((item, index) => {
            const option = element("option", item.label);
            option.value = String(index);
            select.append(option);
        });
        const value = element("p", "", "comparison-value");
        select.addEventListener("change", () => { value.textContent = config.comparisons[Number(select.value)].value; });
        content.append(element("label", "Выберите объект: "), select, value);
        select.dispatchEvent(new Event("change"));
    }

    const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
    const isText = (value) => typeof value === "string" && value.trim() !== "";
    const isList = (value, min, max) => Array.isArray(value) && value.length >= min && value.length <= max;
    const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
    // Те же формы и лимиты, что проверяет normalize_visualization() в study/services.py.
    const validators = {
        wave: (c) => isNumber(c.frequency) && c.frequency >= 0.1 && c.frequency <= 10
            && isNumber(c.amplitude) && c.amplitude >= 0.1 && c.amplitude <= 5,
        sorting: (c) => isList(c.items, 3, 12) && c.items.every(isText),
        graph: (c) => isList(c.points, 2, 20) && c.points.every((p) => isObject(p) && isNumber(p.x) && isNumber(p.y)),
        process: (c) => isList(c.steps, 2, 10) && c.steps.every(isText),
        comparison: (c) => isList(c.comparisons, 2, 4)
            && c.comparisons.every((item) => isObject(item) && isText(item.label) && isText(item.value)),
    };
    const renderers = { wave: renderWave, sorting: renderSorting, graph: renderGraph, process: renderProcess, comparison: renderComparison };

    const kind = visualization.type;
    const config = visualization.config;
    const render = Object.prototype.hasOwnProperty.call(renderers, kind) ? renderers[kind] : null;
    if (!render || !isObject(config) || !validators[kind](config)) {
        console.warn("Визуализация не показана: неизвестный тип или неверный config.");
        return;
    }
    try {
        render(config);
    } catch (error) {
        content.replaceChildren();
        console.warn("Не удалось отрисовать визуализацию.", error);
        return;
    }
    // Блок показываем только после успешной отрисовки, чтобы не оставлять пустой заголовок.
    title.textContent = typeof visualization.title === "string" ? visualization.title : "";
    description.textContent = typeof visualization.description === "string" ? visualization.description : "";
    section.hidden = false;
})();
