(() => {
  "use strict";

  document.title = "To Do List";

  const USERNAME = "bruno";
  const PASSWORD = "asdfg123";
  const STORAGE_KEY = "bruno-todo-list-v1";
  const SESSION_KEY = "bruno-todo-authenticated";

  const loginView = document.querySelector("#loginView");
  const appView = document.querySelector("#appView");
  const loginForm = document.querySelector("#loginForm");
  const loginError = document.querySelector("#loginError");
  const logoutButton = document.querySelector("#logoutButton");
  const addSectionForm = document.querySelector("#addSectionForm");
  const sectionsList = document.querySelector("#sectionsList");
  const sectionTemplate = document.querySelector("#sectionTemplate");
  const taskTemplate = document.querySelector("#taskTemplate");
  const progressText = document.querySelector("#progressText");
  const progressPercent = document.querySelector("#progressPercent");
  const progressBar = document.querySelector("#progressBar");
  const progressTrack = document.querySelector(".progress-track");
  const saveStatus = document.querySelector("#saveStatus");
  const confirmDialog = document.querySelector("#confirmDialog");
  const confirmMessage = document.querySelector("#confirmMessage");

  let state = loadState();
  let pendingDelete = null;

  function createId() {
    if (globalThis.crypto?.randomUUID) {
      return crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function defaultState() {
    return {
      sections: [
        {
          id: createId(),
          title: "Things to do",
          tasks: [
            { id: createId(), text: "Add your first real task", completed: false }
          ]
        }
      ]
    };
  }

  function loadState() {
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (!stored) return defaultState();

      const parsed = JSON.parse(stored);
      if (!parsed || !Array.isArray(parsed.sections)) return defaultState();

      return {
        sections: parsed.sections
          .filter((section) => section && typeof section.title === "string" && Array.isArray(section.tasks))
          .map((section) => ({
            id: String(section.id || createId()),
            title: section.title.slice(0, 80),
            tasks: section.tasks
              .filter((task) => task && typeof task.text === "string")
              .map((task) => ({
                id: String(task.id || createId()),
                text: task.text.slice(0, 160),
                completed: Boolean(task.completed)
              }))
          }))
      };
    } catch (error) {
      console.warn("Could not load saved to-do data.", error);
      return defaultState();
    }
  }

  function saveState() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      saveStatus.textContent = `All changes saved on this device at ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    } catch (error) {
      saveStatus.textContent = "Could not save changes. Check browser storage settings.";
      console.error("Could not save to-do data.", error);
    }
  }

  function setAuthenticated(isAuthenticated) {
    loginView.hidden = isAuthenticated;
    appView.hidden = !isAuthenticated;

    if (isAuthenticated) {
      sessionStorage.setItem(SESSION_KEY, "yes");
      render();
    } else {
      sessionStorage.removeItem(SESSION_KEY);
      loginForm.reset();
      loginError.hidden = true;
      document.querySelector("#username").focus();
    }
  }

  function getTotals(tasks) {
    const completed = tasks.filter((task) => task.completed).length;
    return { completed, total: tasks.length };
  }

  function updateOverallProgress() {
    const allTasks = state.sections.flatMap((section) => section.tasks);
    const { completed, total } = getTotals(allTasks);
    const percent = total === 0 ? 0 : Math.round((completed / total) * 100);
    const noun = total === 1 ? "task" : "tasks";

    progressText.textContent = `${completed} of ${total} ${noun} complete`;
    progressPercent.textContent = `${percent}%`;
    progressBar.style.width = `${percent}%`;
    progressTrack.setAttribute("aria-valuenow", String(percent));
  }

  function render() {
    sectionsList.replaceChildren();

    state.sections.forEach((section) => {
      const sectionNode = sectionTemplate.content.firstElementChild.cloneNode(true);
      const title = sectionNode.querySelector(".section-title");
      const sectionProgress = sectionNode.querySelector(".section-progress");
      const taskList = sectionNode.querySelector(".task-list");
      const deleteSectionButton = sectionNode.querySelector(".delete-section");
      const addTaskForm = sectionNode.querySelector(".add-task-form");
      const newTaskInput = sectionNode.querySelector(".new-task-input");
      const newTaskLabel = addTaskForm.querySelector("label");

      title.textContent = section.title;
      const { completed, total } = getTotals(section.tasks);
      sectionProgress.textContent = `${completed}/${total} complete`;
      deleteSectionButton.setAttribute("aria-label", `Delete section ${section.title}`);
      newTaskLabel.textContent = `New task for ${section.title}`;
      newTaskInput.setAttribute("aria-label", `New task for ${section.title}`);

      section.tasks.forEach((task) => {
        const taskNode = taskTemplate.content.firstElementChild.cloneNode(true);
        const checkbox = taskNode.querySelector(".task-checkbox");
        const taskText = taskNode.querySelector(".task-text");
        const deleteTaskButton = taskNode.querySelector(".delete-task");

        checkbox.checked = task.completed;
        checkbox.setAttribute("aria-label", `${task.completed ? "Mark incomplete" : "Mark complete"}: ${task.text}`);
        taskText.textContent = task.text;
        deleteTaskButton.setAttribute("aria-label", `Delete task ${task.text}`);

        checkbox.addEventListener("change", () => {
          task.completed = checkbox.checked;
          saveState();
          render();
        });

        deleteTaskButton.addEventListener("click", () => {
          askToDelete(`Are you sure you want to delete the task “${task.text}”?`, () => {
            section.tasks = section.tasks.filter((item) => item.id !== task.id);
          });
        });

        taskList.append(taskNode);
      });

      addTaskForm.addEventListener("submit", (event) => {
        event.preventDefault();
        const text = newTaskInput.value.trim();
        if (!text) return;

        section.tasks.push({ id: createId(), text, completed: false });
        saveState();
        render();

        const renderedSections = sectionsList.querySelectorAll(".todo-section");
        const currentSection = renderedSections[state.sections.findIndex((item) => item.id === section.id)];
        currentSection?.querySelector(".new-task-input")?.focus();
      });

      deleteSectionButton.addEventListener("click", () => {
        const taskCount = section.tasks.length;
        const detail = taskCount ? ` It contains ${taskCount} ${taskCount === 1 ? "task" : "tasks"}.` : "";
        askToDelete(`Are you sure you want to delete the section “${section.title}”?${detail}`, () => {
          state.sections = state.sections.filter((item) => item.id !== section.id);
        });
      });

      sectionsList.append(sectionNode);
    });

    updateOverallProgress();
  }

  function askToDelete(message, action) {
    pendingDelete = action;
    confirmMessage.textContent = message;
    confirmDialog.showModal();
  }

  loginForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(loginForm);
    const username = String(data.get("username") || "").trim();
    const password = String(data.get("password") || "");

    if (username === USERNAME && password === PASSWORD) {
      loginError.hidden = true;
      setAuthenticated(true);
      return;
    }

    loginError.hidden = false;
    document.querySelector("#password").select();
  });

  logoutButton.addEventListener("click", () => setAuthenticated(false));

  addSectionForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const input = document.querySelector("#newSectionTitle");
    const title = input.value.trim();
    if (!title) return;

    state.sections.push({ id: createId(), title, tasks: [] });
    input.value = "";
    saveState();
    render();
    input.focus();
  });

  confirmDialog.addEventListener("close", () => {
    if (confirmDialog.returnValue === "confirm" && pendingDelete) {
      pendingDelete();
      saveState();
      render();
    }
    pendingDelete = null;
  });

  confirmDialog.addEventListener("cancel", () => {
    pendingDelete = null;
  });

  if (sessionStorage.getItem(SESSION_KEY) === "yes") {
    setAuthenticated(true);
  } else {
    setAuthenticated(false);
  }
})();
