import { agentRequest } from "./agents-api";

export type PersonaTeamSnapshot = {
  organization?: { display_name?: string };
  agents: Array<{
    id: string; display_name: string; state: string; job_title?: string;
    responsibility_summary?: string; primary_space_id?: string;
    persona_assignments?: Array<{ persona_id: string; assignment_role?: string; state: string }>;
    project_grants?: Array<{ project_id: string; role: string; state: string }>;
  }>;
  spaces?: Array<{ id: string; name: string }>;
  current_work: Array<{
    id: string; project_id: string; assigned_agent_id?: string; agent?: string;
    task_title?: string; source_type?: string; state: string;
    execution_summary?: { current_phase?: string; attention_reasons?: string[] };
  }>;
};

/** Read-only projection: no Task or Job is created while loading the workspace. */
export const personaWorkspaceApi = {
  async team(projectId: string): Promise<PersonaTeamSnapshot> {
    const query = new URLSearchParams({ scope: "project", project_id: projectId });
    const value = await agentRequest<PersonaTeamSnapshot>(`/api/operations/command-center?${query}`);
    if (!value || !Array.isArray(value.agents) || !Array.isArray(value.current_work)) throw new Error("担当Agentと仕事の応答を照合できません。");
    return value;
  },
};
