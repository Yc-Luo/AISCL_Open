import api from './client'

export interface Course {
    id: string
    name: string
    semester: string
    teacher_id: string
    description?: string
    students: string[]
    invite_code: string
    experiment_template_key?: string
    experiment_template_label?: string
    experiment_template_release_id?: string
    experiment_template_release_note?: string
    experiment_template_source?: string
    experiment_template_bound_at?: string
    initial_task_document_title?: string
    initial_task_document_content?: string
    created_at: string
}

export interface ExperimentTemplateOption {
    key: string
    label: string
    source?: string
    release_id?: string
    release_note?: string
    group_condition?: string
    ai_mode?: 'single_agent' | 'multi_agent'
    process_mode?: 'on' | 'off'
    rule_set?: string
    stage_sequence?: string[]
    teacher_summary?: string
}

export interface CourseAISettings {
    ai_scaffold_mode: 'single_agent' | 'multi_agent'
    process_scaffold_mode: 'on' | 'off'
    collaboration_memory_enabled: boolean
    auto_prompt_enabled: boolean
}

export interface CourseWebSearchPolicy {
    learner_enabled: boolean
    ai_fallback_enabled: boolean
}

export interface CourseWebSearchPolicyResponse {
    policy: CourseWebSearchPolicy
    platform_ready: CourseWebSearchPolicy
}

export type BuiltinRoleId = 'evidence_researcher' | 'viewpoint_challenger' | 'feedback_prompter' | 'problem_progressor'

export interface BuiltinLearningDesignRole {
    id: BuiltinRoleId
    enabled: boolean
    prompt: string
}

export interface CustomLearningDesignRole {
    id: `custom_${string}`
    enabled: boolean
    prompt: string
    name: string
    routing_anchor: BuiltinRoleId
}

export type LearningDesignRole = BuiltinLearningDesignRole | CustomLearningDesignRole

export interface StageItem {
    id: 'problem_construction' | 'meaning_exploration' | 'explanation_integration' | 'application_solution'
    name: string
    activity_guidance: string
}

export interface LearningDesignModelOption {
    id: string
    name: string
}

export interface LearningDesignModelAssignments {
    default_model_id: string | null
    role_model_ids: Record<string, string>
}

export interface LearningDesign {
    roles: LearningDesignRole[]
    orchestration_mode: 'adaptive' | 'single' | 'parallel' | 'debate' | 'pipeline'
    stages: StageItem[]
    model_assignments?: LearningDesignModelAssignments | null
}

export interface DesignSnapshot extends LearningDesign {
    revision: string
}

export interface DesignRevisionInfo {
    revision: string
    published_at: string | null
    restored_from: string | null
    orchestration_mode: LearningDesign['orchestration_mode']
}

export interface LearningDesignGroup {
    id: string
    name: string
    revision: string | null
    effective_at: string | null
}

export interface Student {
    id: string
    username: string
    email: string
    student_number?: string | null
    avatar_url?: string
}

export interface StudentImportItem {
    username: string
    student_number: string
}

export interface StudentImportResult {
    row: number
    username: string
    student_number: string
    status: 'created' | 'linked' | 'skipped' | 'failed'
    message: string
    user_id?: string
}

export interface StudentImportResponse {
    created_count: number
    linked_count: number
    skipped_count: number
    failed_count: number
    results: StudentImportResult[]
}

export const courseService = {
    getCourses: async (): Promise<Course[]> => {
        const response = await api.get('/courses')
        return response.data.courses // Backend returns { courses: [...] }
    },

    getExperimentTemplates: async (): Promise<ExperimentTemplateOption[]> => {
        const response = await api.get('/courses/experiment-templates')
        return response.data.templates || []
    },

    createCourse: async (data: { name: string; semester: string; description?: string; initial_task_document_title?: string; initial_task_document_content?: string }) => {
        const response = await api.post('/courses', data)
        return response.data
    },

    deleteCourse: async (courseId: string) => {
        await api.delete(`/courses/${courseId}`)
    },

    updateCourse: async (courseId: string, data: { name?: string; semester?: string; description?: string; initial_task_document_title?: string; initial_task_document_content?: string }) => {
        const response = await api.put(`/courses/${courseId}`, data)
        return response.data
    },

    getCourseAISettings: async (courseId: string): Promise<CourseAISettings | null> => {
        const response = await api.get<{ settings: CourseAISettings | null }>(`/courses/${encodeURIComponent(courseId)}/ai-settings`)
        return response.data.settings
    },

    updateCourseAISettings: async (courseId: string, settings: CourseAISettings): Promise<CourseAISettings | null> => {
        const response = await api.put<{ settings: CourseAISettings | null }>(`/courses/${encodeURIComponent(courseId)}/ai-settings`, {
            ai_scaffold_mode: settings.ai_scaffold_mode,
            process_scaffold_mode: settings.process_scaffold_mode,
            collaboration_memory_enabled: settings.collaboration_memory_enabled,
            auto_prompt_enabled: settings.auto_prompt_enabled,
        })
        return response.data.settings
    },

    getCourseWebSearchPolicy: async (courseId: string): Promise<CourseWebSearchPolicyResponse> => {
        const response = await api.get<CourseWebSearchPolicyResponse>(`/courses/${encodeURIComponent(courseId)}/web-search-policy`)
        return response.data
    },

    updateCourseWebSearchPolicy: async (courseId: string, policy: CourseWebSearchPolicy): Promise<CourseWebSearchPolicyResponse> => {
        const response = await api.put<CourseWebSearchPolicyResponse>(`/courses/${encodeURIComponent(courseId)}/web-search-policy`, {
            learner_enabled: policy.learner_enabled,
            ai_fallback_enabled: policy.ai_fallback_enabled,
        })
        return response.data
    },

    getCourseStudents: async (courseId: string): Promise<Student[]> => {
        const response = await api.get(`/courses/${courseId}/students`)
        return response.data.students
    },

    getLearningDesign: async (courseId: string): Promise<DesignSnapshot | null> => {
        const response = await api.get<{ design: DesignSnapshot | null }>(`/courses/${encodeURIComponent(courseId)}/learning-design`)
        return response.data.design
    },

    getLearningDesignModels: async (courseId: string): Promise<LearningDesignModelOption[]> => {
        const response = await api.get<{ models: LearningDesignModelOption[] }>(`/courses/${encodeURIComponent(courseId)}/learning-design/models`)
        return response.data.models.map(({ id, name }) => ({ id, name }))
    },

    saveLearningDesign: async (courseId: string, design: LearningDesign, expectedRevision: string | null): Promise<DesignSnapshot | null> => {
        const response = await api.put<{ design: DesignSnapshot | null }>(`/courses/${encodeURIComponent(courseId)}/learning-design`, design, {
            params: { expected_revision: expectedRevision ?? '' },
        })
        return response.data.design
    },

    applyLearningDesign: async (courseId: string, projectId: string, expectedRevision: string): Promise<{ project_id: string; revision: string }> => {
        const response = await api.post<{ project_id: string; revision: string }>(
            `/courses/${encodeURIComponent(courseId)}/learning-design/projects/${encodeURIComponent(projectId)}`, undefined,
            { params: { expected_revision: expectedRevision } },
        )
        return response.data
    },

    listLearningDesignRevisions: async (courseId: string, skip: number) => {
        const response = await api.get<{ revisions: DesignRevisionInfo[]; next_skip: number | null }>(
            `/courses/${encodeURIComponent(courseId)}/learning-design/revisions`, { params: { skip } },
        )
        return response.data
    },

    getLearningDesignRevision: async (courseId: string, revision: string) => {
        const response = await api.get<{ design: DesignSnapshot }>(
            `/courses/${encodeURIComponent(courseId)}/learning-design/revisions/${encodeURIComponent(revision)}`,
        )
        return response.data.design
    },

    restoreLearningDesignRevision: async (courseId: string, revision: string, expectedRevision: string) => {
        const response = await api.post<{ design: DesignSnapshot }>(
            `/courses/${encodeURIComponent(courseId)}/learning-design/revisions/${encodeURIComponent(revision)}/restore`,
            undefined, { params: { expected_revision: expectedRevision } },
        )
        return response.data.design
    },

    listLearningDesignGroups: async (courseId: string, skip: number) => {
        const response = await api.get<{ groups: LearningDesignGroup[]; next_skip: number | null }>(
            `/courses/${encodeURIComponent(courseId)}/learning-design/groups`, { params: { skip } },
        )
        return response.data
    },

    removeStudent: async (courseId: string, studentId: string) => {
        await api.delete(`/courses/${courseId}/students/${studentId}`)
    },

    addStudentToCourse: async (courseId: string, studentId: string) => {
        const response = await api.post(`/courses/${courseId}/students?student_id=${studentId}`)
        return response.data
    },

    bulkImportStudents: async (
        courseId: string,
        data: { students: StudentImportItem[] }
    ): Promise<StudentImportResponse> => {
        const response = await api.post(`/courses/${courseId}/students/bulk-import`, data)
        return response.data
    },

    getStudentProgress: async (studentId: string) => {
        const response = await api.get(`/analytics/projects/student/${studentId}/progress`)
        return response.data
    }
}
