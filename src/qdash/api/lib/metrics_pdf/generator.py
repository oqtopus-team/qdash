"""Metrics PDF report generator orchestrating statistics, charts, and page drawing."""

from __future__ import annotations

import io
import logging
import math
from typing import TYPE_CHECKING, TypeVar

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from qdash.api.lib.metrics_pdf.charts import (
    create_cdf_chart,
    create_coupling_graph,
    create_qubit_heatmap,
)
from qdash.api.lib.metrics_pdf.pages import PageRenderer
from qdash.api.lib.metrics_pdf.statistics import (
    calculate_statistics,
    cdf_series,
    collect_summary_metrics,
    expected_total_count,
    filter_coupling_by_direction,
    map_config_to_schema_key,
)
from qdash.common.config.metrics import load_metrics_config
from qdash.common.config.topology import TopologyDefinition, load_topology
from qdash.common.visualization.chip_geometry import (
    ChipGeometry,
    build_chip_geometry,
    chip_geometry_from_topology,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.api.lib.metrics_pdf.types import (
        MetricData,
        MetricType,
        SelectionMode,
        SummaryMetricRow,
    )
    from qdash.api.schemas.metrics import ChipMetricsResponse
    from qdash.common.config.metrics import CdfGroup, MetricMetadata

logger = logging.getLogger(__name__)

_RowT = TypeVar("_RowT")


class MetricsPDFGenerator:
    """Generate PDF reports for chip metrics using Plotly and ReportLab."""

    def __init__(
        self,
        metrics_response: ChipMetricsResponse,
        within_hours: int | None = None,
        selection_mode: SelectionMode = "latest",
        topology_id: str | None = None,
    ) -> None:
        """Initialize the PDF generator.

        Args:
            metrics_response: The chip metrics data to include in the report
            within_hours: Time range filter applied to the data
            selection_mode: Selection mode used ("latest", "best", or "average")
            topology_id: Optional topology ID for MUX-based layout
        """
        self.metrics_response = metrics_response
        self.within_hours = within_hours
        self.selection_mode = selection_mode
        self.config = load_metrics_config()
        self.width, self.height = A4

        self.topology: TopologyDefinition | None = None
        if topology_id is not None and topology_id != "":
            try:
                self.topology = load_topology(topology_id)
            except Exception as e:
                logger.warning("Failed to load topology %s: %s", topology_id, e)

        self._geometry: ChipGeometry
        if self.topology:
            self._geometry = chip_geometry_from_topology(self.topology)
        else:
            n = metrics_response.qubit_count
            self._geometry = build_chip_geometry(n_qubits=n, grid_size=int(math.sqrt(n)))

        self.n_qubits = self._geometry.n_qubits
        self.grid_size = self._geometry.grid_size
        self._pages = PageRenderer(self.width, self.height, metrics_response.chip_id)

    def generate_pdf(self) -> io.BytesIO:
        """Generate the complete PDF report.

        Returns:
            BytesIO buffer containing the PDF data
        """
        buffer = io.BytesIO()
        c = canvas.Canvas(buffer, pagesize=A4)

        self._pages.draw_cover_page(c, self._cover_items())
        c.showPage()
        self._draw_summary_pages(c)

        page_num = 1
        qubit_metrics = self.metrics_response.qubit_metrics
        for metric_key, metric_meta in self.config.qubit_metrics.items():
            metric_data = qubit_metrics.get(map_config_to_schema_key(metric_key, "qubit"))
            if metric_data is not None and len(metric_data) > 0:
                self._draw_metric_page(
                    c, metric_meta, metric_meta.title, metric_data, "qubit", page_num
                )
                c.showPage()
                page_num += 1

        # One page per coupling direction (forward / reverse)
        coupling_metrics = self.metrics_response.coupling_metrics
        for metric_key, metric_meta in self.config.coupling_metrics.items():
            metric_data = coupling_metrics.get(metric_key)
            if metric_data is None or len(metric_data) == 0:
                continue
            for direction in ("forward", "reverse"):
                directed_data = filter_coupling_by_direction(metric_data, direction, self.topology)
                if not directed_data:
                    continue
                title = f"{metric_meta.title} ({direction.capitalize()})"
                self._draw_metric_page(c, metric_meta, title, directed_data, "coupling", page_num)
                c.showPage()
                page_num += 1

        cdf_groups: tuple[tuple[MetricType, list[CdfGroup]], ...] = (
            ("qubit", self.config.cdf_groups.qubit),
            ("coupling", self.config.cdf_groups.coupling),
        )
        for metric_type, groups in cdf_groups:
            for cdf_group in groups:
                series = cdf_series(cdf_group, metric_type, self.metrics_response, self.config)
                if not series:
                    continue
                self._pages.draw_cdf_page(
                    c,
                    title=cdf_group.title,
                    unit=cdf_group.unit,
                    figure=create_cdf_chart(cdf_group, series),
                    page_num=page_num,
                )
                c.showPage()
                page_num += 1

        c.save()
        buffer.seek(0)
        return buffer

    def _cover_items(self) -> list[tuple[str, str]]:
        """Return the (label, value) report parameters shown on the cover page."""
        hours = self.within_hours
        return [
            ("Chip ID", self.metrics_response.chip_id),
            ("Username", self.metrics_response.username),
            ("Qubit Count", str(self.n_qubits)),
            ("Grid Size", f"{self.grid_size} x {self.grid_size}"),
            ("Topology", self.topology.name if self.topology else "Default Grid"),
            ("Time Range", f"Last {hours} hours" if hours not in (None, 0) else "All time"),
            ("Selection Mode", self.selection_mode.capitalize()),
        ]

    def _summary_rows_per_page(self) -> int:
        """Return how many data rows fit above the footer on one summary page."""
        return self._pages.summary_rows_per_page()

    def _paginate_summary_rows(self, rows: Sequence[_RowT]) -> list[list[_RowT]]:
        """Split summary rows into page-sized chunks, keeping one page when empty."""
        if not rows:
            return [[]]
        per_page = self._summary_rows_per_page()
        return [list(rows[i : i + per_page]) for i in range(0, len(rows), per_page)]

    def _draw_summary_pages(self, c: canvas.Canvas) -> None:
        """Draw the metrics summary table across as many pages as it needs."""
        rows = collect_summary_metrics(
            self.metrics_response, self.config, self.n_qubits, self.topology
        )
        pages = self._paginate_summary_rows(rows)
        for page_index, page_rows in enumerate(pages, start=1):
            self._draw_summary_page(c, page_rows, page_index, len(pages))
            c.showPage()

    def _draw_summary_page(
        self,
        c: canvas.Canvas,
        rows: list[SummaryMetricRow],
        page_index: int = 1,
        page_count: int = 1,
    ) -> None:
        """Draw one summary page with the given metric rows in a table."""
        self._pages.draw_summary_page(c, rows, page_index, page_count)

    def _draw_metric_page(
        self,
        c: canvas.Canvas,
        metric_meta: MetricMetadata,
        title: str,
        metric_data: MetricData,
        metric_type: MetricType,
        page_num: int,
    ) -> None:
        """Draw a metric page with a qubit heatmap or a coupling graph."""
        total_count = expected_total_count(metric_type, metric_data, self.n_qubits, self.topology)
        stats = calculate_statistics(metric_data, metric_meta.scale, total_count)
        if metric_type == "qubit":
            figure = create_qubit_heatmap(
                metric_data=metric_data,
                geometry=self._geometry,
                metric_scale=metric_meta.scale,
                metric_title=title,
                metric_unit=metric_meta.unit,
            )
        else:
            figure = create_coupling_graph(
                metric_data, metric_meta.scale, self._geometry, self.topology
            )
        self._pages.draw_metric_page(c, title, metric_meta.unit, figure, stats, page_num)
