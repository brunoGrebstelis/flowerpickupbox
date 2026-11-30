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
  const editDialog = document.querySelector("#editDialog");
  const editForm = document.querySelector("#editForm");
  const editTitle = document.querySelector("#editTitle");
  const editLabel = document.querySelector("#editLabel");
  const editText = document.querySelector("#editText");
  const editCancelButton = document.querySelector("#editCancelButton");
  const confirmDialog = document.querySelector("#confirmDialog");
  const confirmMessage = document.querySelector("#confirmMessage");

  let state = loadState();
  let pendingEdit = null;
  let pendingDelete = null;
  let dragState = null;
  let sectionPointerState = null;
  let dragScrollVelocity = 0;
  let dragScrollFrame = null;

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
      const sectionHeader = sectionNode.querySelector(".section-header");
      const title = sectionNode.querySelector(".section-title");
      const sectionProgress = sectionNode.querySelector(".section-progress");
      const taskList = sectionNode.querySelector(".task-list");
      const editSectionButton = sectionNode.querySelector(".edit-section");
      const deleteSectionButton = sectionNode.querySelector(".delete-section");
      const addTaskForm = sectionNode.querySelector(".add-task-form");
      const newTaskInput = sectionNode.querySelector(".new-task-input");
      const newTaskLabel = addTaskForm.querySelector("label");

      sectionNode.dataset.sectionId = section.id;
      taskList.dataset.sectionId = section.id;
      title.textContent = section.title;
      const { completed, total } = getTotals(section.tasks);
      sectionProgress.textContent = `${completed}/${total} complete`;
      editSectionButton.setAttribute("aria-label", `Edit section ${section.title}`);
      deleteSectionButton.setAttribute("aria-label", `Delete section ${section.title}`);
      newTaskLabel.textContent = `New task for ${section.title}`;
      newTaskInput.setAttribute("aria-label", `New task for ${section.title}`);

      sectionHeader.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || event.target.closest("button, input")) return;
        beginSectionPointer(event, sectionNode, sectionHeader);
      });

      sectionHeader.addEventListener("pointermove", moveSectionPointer);
      sectionHeader.addEventListener("pointerup", finishSectionPointer);
      sectionHeader.addEventListener("pointercancel", cancelSectionPointer);

      taskList.addEventListener("dragover", (event) => {
        if (dragState?.type !== "task") return;

        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = "move";

        const otherTasks = [...taskList.querySelectorAll(".task-row:not(.is-dragging)")];
        const nextTask = otherTasks.find((taskRow) => {
          const bounds = taskRow.getBoundingClientRect();
          return event.clientY < bounds.top + bounds.height / 2;
        });

        if (nextTask) {
          taskList.insertBefore(dragState.element, nextTask);
        } else {
          taskList.append(dragState.element);
        }
      });

      editSectionButton.addEventListener("click", () => {
        openEditDialog({
          title: "Edit section",
          label: "Section name",
          value: section.title,
          maxLength: 80,
          onSave: (value) => {
            section.title = value;
          }
        });
      });

      section.tasks.forEach((task) => {
        const taskNode = taskTemplate.content.firstElementChild.cloneNode(true);
        const checkbox = taskNode.querySelector(".task-checkbox");
        const taskText = taskNode.querySelector(".task-text");
        const editTaskButton = taskNode.querySelector(".edit-task");
        const deleteTaskButton = taskNode.querySelector(".delete-task");

        taskNode.dataset.taskId = task.id;
        taskNode.draggable = true;
        checkbox.checked = task.completed;
        checkbox.setAttribute("aria-label", `${task.completed ? "Mark incomplete" : "Mark complete"}: ${task.text}`);
        taskText.textContent = task.text;
        editTaskButton.setAttribute("aria-label", `Edit task ${task.text}`);
        deleteTaskButton.setAttribute("aria-label", `Delete task ${task.text}`);

        taskNode.addEventListener("dragstart", (event) => {
          if (event.target.closest("button, input, .checkmark")) {
            event.preventDefault();
            return;
          }

          event.stopPropagation();
          startDrag(event, "task", taskNode);
        });

        taskNode.addEventListener("dragend", (event) => {
          event.stopPropagation();
          cancelUnfinishedDrag();
        });

        checkbox.addEventListener("change", () => {
          task.completed = checkbox.checked;
          saveState();
          render();
        });

        editTaskButton.addEventListener("click", () => {
          openEditDialog({
            title: "Edit task",
            label: "Task text",
            value: task.text,
            maxLength: 160,
            onSave: (value) => {
              task.text = value;
            }
          });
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

  function beginSectionPointer(event, element, header) {
    sectionPointerState = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      lastX: event.clientX,
      lastY: event.clientY,
      element,
      header,
      active: false
    };

    header.setPointerCapture(event.pointerId);
  }

  function activateSectionPointerDrag() {
    if (!sectionPointerState || sectionPointerState.active) return;

    const placeholder = document.createElement("div");
    placeholder.className = "section-drop-placeholder";
    placeholder.setAttribute("aria-hidden", "true");
    sectionPointerState.element.insertAdjacentElement("afterend", placeholder);

    sectionPointerState.active = true;
    dragState = {
      type: "section",
      element: sectionPointerState.element,
      placeholder
    };
    document.body.classList.add("is-reordering");
    dragState.element.classList.add("is-dragging");
  }

  function moveSectionPointer(event) {
    if (!sectionPointerState || event.pointerId !== sectionPointerState.pointerId) return;

    sectionPointerState.lastX = event.clientX;
    sectionPointerState.lastY = event.clientY;

    if (!sectionPointerState.active) {
      const distance = Math.hypot(
        event.clientX - sectionPointerState.startX,
        event.clientY - sectionPointerState.startY
      );
      if (distance < 6) return;
      activateSectionPointerDrag();
    }

    event.preventDefault();
    updateDragAutoScroll(event.clientY);
    positionSectionPlaceholder(event.clientX, event.clientY);
  }

  function positionSectionPlaceholder(pointerX, pointerY) {
    if (!sectionPointerState?.active || dragState?.type !== "section") return;

    const target = document.elementFromPoint(pointerX, pointerY)?.closest(".todo-section");
    if (!target || target === dragState.element) return;

    const targetHeader = target.querySelector(".section-header");
    const bounds = targetHeader.getBoundingClientRect();
    const insertAfter = pointerY > bounds.top + bounds.height / 2;
    sectionsList.insertBefore(
      dragState.placeholder,
      insertAfter ? target.nextSibling : target
    );
  }

  function finishSectionPointer(event) {
    if (!sectionPointerState || event.pointerId !== sectionPointerState.pointerId) return;

    const pointerState = sectionPointerState;
    if (pointerState.header.hasPointerCapture(event.pointerId)) {
      pointerState.header.releasePointerCapture(event.pointerId);
    }

    if (!pointerState.active) {
      sectionPointerState = null;
      return;
    }

    event.preventDefault();
    positionSectionPlaceholder(event.clientX, event.clientY);
    sectionsList.insertBefore(dragState.element, dragState.placeholder);
    dragState.placeholder.remove();
    commitDomOrder();
    dragState.element.classList.remove("is-dragging");
    dragState = null;
    sectionPointerState = null;
    stopDragAutoScroll();
    document.body.classList.remove("is-reordering");
    saveState();
    render();
  }

  function cancelSectionPointer(event) {
    if (!sectionPointerState || event.pointerId !== sectionPointerState.pointerId) return;

    const pointerState = sectionPointerState;
    if (pointerState.header.hasPointerCapture(event.pointerId)) {
      pointerState.header.releasePointerCapture(event.pointerId);
    }

    if (pointerState.active && dragState?.type === "section") {
      dragState.element.classList.remove("is-dragging");
      dragState.placeholder?.remove();
      dragState = null;
    }

    sectionPointerState = null;
    stopDragAutoScroll();
    document.body.classList.remove("is-reordering");
    render();
  }

  function startDrag(event, type, element) {
    dragState = { type, element, placeholder: null };
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", type);
    document.body.classList.add("is-reordering");
    requestAnimationFrame(() => element.classList.add("is-dragging"));
  }

  function cancelUnfinishedDrag() {
    if (!dragState) return;

    dragState.element.classList.remove("is-dragging");
    dragState.placeholder?.remove();
    dragState = null;
    stopDragAutoScroll();
    document.body.classList.remove("is-reordering");
    render();
  }

  function updateDragAutoScroll(pointerY) {
    const edgeSize = Math.min(120, window.innerHeight * 0.2);

    if (pointerY < edgeSize) {
      dragScrollVelocity = -Math.ceil(16 * (1 - pointerY / edgeSize));
    } else if (pointerY > window.innerHeight - edgeSize) {
      dragScrollVelocity = Math.ceil(16 * ((pointerY - (window.innerHeight - edgeSize)) / edgeSize));
    } else {
      dragScrollVelocity = 0;
    }

    if (dragScrollVelocity !== 0 && dragScrollFrame === null) {
      dragScrollFrame = requestAnimationFrame(runDragAutoScroll);
    }
  }

  function runDragAutoScroll() {
    dragScrollFrame = null;
    if (!dragState || dragScrollVelocity === 0) return;

    window.scrollBy(0, dragScrollVelocity);
    if (sectionPointerState?.active) {
      positionSectionPlaceholder(sectionPointerState.lastX, sectionPointerState.lastY);
    }
    dragScrollFrame = requestAnimationFrame(runDragAutoScroll);
  }

  function stopDragAutoScroll() {
    dragScrollVelocity = 0;
    if (dragScrollFrame !== null) {
      cancelAnimationFrame(dragScrollFrame);
      dragScrollFrame = null;
    }
  }

  function commitDomOrder() {
    const sectionsById = new Map(state.sections.map((section) => [section.id, section]));
    const tasksById = new Map(
      state.sections.flatMap((section) => section.tasks.map((task) => [task.id, task]))
    );

    state.sections = [...sectionsList.children]
      .map((sectionNode) => {
        const section = sectionsById.get(sectionNode.dataset.sectionId);
        if (!section) return null;

        const taskList = sectionNode.querySelector(".task-list");
        section.tasks = [...taskList.children]
          .map((taskNode) => tasksById.get(taskNode.dataset.taskId))
          .filter(Boolean);

        return section;
      })
      .filter(Boolean);
  }

  function openEditDialog({ title, label, value, maxLength, onSave }) {
    pendingEdit = onSave;
    editTitle.textContent = title;
    editLabel.textContent = label;
    editText.value = value;
    editText.maxLength = maxLength;
    editText.setCustomValidity("");
    editDialog.showModal();
    editText.focus();
    editText.select();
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

  document.addEventListener("dragover", (event) => {
    if (!dragState) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    updateDragAutoScroll(event.clientY);
  });

  document.addEventListener("wheel", (event) => {
    if (!dragState) return;
    event.preventDefault();
    window.scrollBy(0, event.deltaY);
    if (sectionPointerState?.active) {
      positionSectionPlaceholder(sectionPointerState.lastX, sectionPointerState.lastY);
    }
  }, { passive: false });

  sectionsList.addEventListener("drop", (event) => {
    if (!dragState) return;

    event.preventDefault();
    event.stopPropagation();

    if (dragState.type === "section" && dragState.placeholder) {
      sectionsList.insertBefore(dragState.element, dragState.placeholder);
      dragState.placeholder.remove();
    }

    commitDomOrder();
    dragState.element.classList.remove("is-dragging");
    dragState = null;
    stopDragAutoScroll();
    document.body.classList.remove("is-reordering");
    saveState();
    render();
  });

  editForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const value = editText.value.trim();

    if (!value) {
      editText.setCustomValidity("Please enter some text.");
      editText.reportValidity();
      return;
    }

    if (pendingEdit) {
      pendingEdit(value);
      saveState();
      render();
    }

    editDialog.close();
  });

  editText.addEventListener("input", () => editText.setCustomValidity(""));
  editCancelButton.addEventListener("click", () => editDialog.close());
  editDialog.addEventListener("close", () => {
    pendingEdit = null;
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
