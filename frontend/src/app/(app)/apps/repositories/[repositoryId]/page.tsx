import { RepositoryLanding } from "@/components/apps/repository-landing";
export default async function Page({
  params,
}: {
  params: Promise<{ repositoryId: string }>;
}) {
  const { repositoryId } = await params;
  return <RepositoryLanding repositoryId={repositoryId} />;
}
