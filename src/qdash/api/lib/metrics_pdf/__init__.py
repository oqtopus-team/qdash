"""Metrics PDF report rendered with Plotly charts and ReportLab pages."""

from qdash.api.lib.metrics_pdf.generator import MetricsPDFGenerator
from qdash.api.lib.metrics_pdf.pages import SUMMARY_FOOTER_Y, SUMMARY_TABLE_BOTTOM_LIMIT

__all__ = ["SUMMARY_FOOTER_Y", "SUMMARY_TABLE_BOTTOM_LIMIT", "MetricsPDFGenerator"]
