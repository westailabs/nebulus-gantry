import { create } from 'zustand';
import { tasksApi } from '../services/api';
import type { RunnerPreview, RunnerTask } from '../types/tasks';

interface TaskState {
  tasks: RunnerTask[];
  selected: RunnerTask | null;
  preview: RunnerPreview | null;
  loading: boolean;
  error: string | null;
  confirmApprove: boolean;
  auditIncomplete: boolean;
  loadTasks: () => Promise<void>;
  selectTask: (taskId: string) => Promise<void>;
  createTask: (prompt: string) => Promise<RunnerTask>;
  runPlan: (taskId: string) => Promise<RunnerTask>;
  loadPreview: (previewId: string) => Promise<void>;
  denyPreview: () => Promise<void>;
  setConfirmApprove: (value: boolean) => void;
  approvePreview: () => Promise<void>;
  clearError: () => void;
  clearAuditIncomplete: () => void;
}

export const useTaskStore = create<TaskState>((set, get) => ({
  tasks: [],
  selected: null,
  preview: null,
  loading: false,
  error: null,
  confirmApprove: false,
  auditIncomplete: false,

  clearError: () => set({ error: null }),
  clearAuditIncomplete: () => set({ auditIncomplete: false }),

  loadTasks: async () => {
    set({ loading: true, error: null });
    try {
      const data = await tasksApi.list();
      set({ tasks: data.tasks, loading: false });
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
    }
  },

  selectTask: async (taskId: string) => {
    set({
      loading: true,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
    });
    try {
      const task = await tasksApi.get(taskId);
      let preview: RunnerPreview | null = null;
      if (task.preview_id) {
        preview = await tasksApi.getPreview(task.preview_id);
      }
      const planSteps = preview?.payload?.plan?.steps;
      if (planSteps && planSteps.length > 0) {
        task.plan_steps = planSteps.map((s, i) =>
          typeof s === 'string'
            ? { id: String(i + 1), action: s }
            : {
                id: String(s.id || i + 1),
                action: String(s.action || s),
                summary: s.summary,
              },
        );
      }
      if (preview?.payload?.plan?.summary) {
        task.plan_summary = preview.payload.plan.summary;
      }
      set({ selected: task, preview, loading: false });
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
    }
  },

  createTask: async (prompt: string) => {
    set({
      loading: true,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
    });
    try {
      const task = await tasksApi.create(prompt);
      const { tasks } = get();
      set({
        selected: task,
        preview: null,
        tasks: [task, ...tasks],
        loading: false,
      });
      return task;
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
      throw err;
    }
  },

  runPlan: async (taskId: string) => {
    set({
      loading: true,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
    });
    try {
      const task = await tasksApi.runPlan(taskId);
      let preview: RunnerPreview | null = null;
      if (task.preview_id) {
        preview = await tasksApi.getPreview(task.preview_id);
      }
      const { tasks } = get();
      set({
        selected: task,
        preview,
        tasks: [task, ...tasks.filter((t) => t.task_id !== task.task_id)],
        loading: false,
      });
      return task;
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
      throw err;
    }
  },

  loadPreview: async (previewId: string) => {
    try {
      const preview = await tasksApi.getPreview(previewId);
      set({ preview });
    } catch (err) {
      set({ error: (err as Error).message });
    }
  },

  denyPreview: async () => {
    const { preview } = get();
    if (!preview) return;
    set({ loading: true, error: null, confirmApprove: false });
    try {
      const denied = await tasksApi.denyPreview(
        preview.preview_id,
        preview.content_hash,
      );
      set({ preview: denied, loading: false });
      if (get().selected?.task_id) {
        await get().selectTask(get().selected!.task_id);
      }
      await get().loadTasks();
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
    }
  },

  setConfirmApprove: (value: boolean) => set({ confirmApprove: value }),

  approvePreview: async () => {
    const { preview, confirmApprove } = get();
    if (!preview) return;
    if (!confirmApprove) {
      set({ error: 'Confirm the approve step before applying the preview.' });
      return;
    }
    set({ loading: true, error: null, auditIncomplete: false });
    try {
      const { task, auditIncomplete } = await tasksApi.approvePreview(
        preview.preview_id,
        preview.content_hash,
        true,
      );
      set({
        selected: task,
        confirmApprove: false,
        loading: false,
        auditIncomplete,
      });
      if (task.preview_id) {
        await get().loadPreview(task.preview_id);
      }
      await get().loadTasks();
    } catch (err) {
      set({ error: (err as Error).message, loading: false });
    }
  },
}));
