"use client";

import { useParams } from "next/navigation";

import { ExecutionDiagnosisDetailPageContent } from "@/components/features/evaluations/ExecutionDiagnosisDetailPageContent";

export default function ExecutionDiagnosisPage() {
  const params = useParams<{ evaluationId: string }>();
  return <ExecutionDiagnosisDetailPageContent evaluationId={params.evaluationId} />;
}
