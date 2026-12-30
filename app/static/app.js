const closeIngredientMenus = (except = null) => {
  document.querySelectorAll("[data-ingredient-combobox]").forEach((wrapper) => {
    if (wrapper === except) return;
    wrapper.querySelector(".ingredient-options").hidden = true;
    wrapper.querySelector(".ingredient-search").setAttribute("aria-expanded", "false");
  });
};

const visibleIngredientOptions = (wrapper) => [
  ...wrapper.querySelectorAll(".ingredient-option"),
].filter((option) => !option.hidden);

const openIngredientMenu = (input) => {
  const wrapper = input.closest("[data-ingredient-combobox]");
  const query = input.value.trim().toLowerCase();
  const options = [...wrapper.querySelectorAll(".ingredient-option")];
  const matches = options.filter((option) => !query || option.dataset.search.includes(query));
  const visible = matches.slice(0, 5);
  options.forEach((option) => {
    option.hidden = !visible.includes(option);
  });
  wrapper.querySelector(".ingredient-options").hidden = false;
  wrapper.querySelector(".ingredient-empty").hidden = matches.length > 0;
  wrapper.querySelector(".ingredient-more").hidden = matches.length <= 5;
  input.setAttribute("aria-expanded", "true");
};

document.addEventListener("focusin", (event) => {
  const input = event.target.closest(".ingredient-search");
  if (input) openIngredientMenu(input);
});

document.addEventListener("input", (event) => {
  const input = event.target.closest(".ingredient-search");
  if (!input) return;
  input.closest("[data-ingredient-combobox]").querySelector(".ingredient-id").value = "";
  openIngredientMenu(input);
});

document.addEventListener("click", (event) => {
  const option = event.target.closest(".ingredient-option");
  if (option) {
    const wrapper = option.closest("[data-ingredient-combobox]");
    wrapper.querySelector(".ingredient-id").value = option.dataset.id;
    wrapper.querySelector(".ingredient-search").value = option.dataset.name;
    closeIngredientMenus(wrapper);
    wrapper.querySelector(".ingredient-options").hidden = true;
    wrapper.querySelector(".ingredient-search").setAttribute("aria-expanded", "false");
    return;
  }
  if (!event.target.closest("[data-ingredient-combobox]")) closeIngredientMenus();
});

document.addEventListener("keydown", (event) => {
  const input = event.target.closest(".ingredient-search");
  if (!input) return;
  const wrapper = input.closest("[data-ingredient-combobox]");
  if (event.key === "Escape") {
    closeIngredientMenus();
    input.setAttribute("aria-expanded", "false");
  }
  if (event.key === "Enter" && !wrapper.querySelector(".ingredient-options").hidden) {
    const first = visibleIngredientOptions(wrapper)[0];
    if (first) {
      event.preventDefault();
      first.click();
    }
  }
});

document.querySelectorAll("[data-dynamic-form]").forEach((form) => {
  const container = form.querySelector("[data-dynamic-rows]");
  const addButton = form.querySelector("[data-add-row]");
  if (!container || !addButton) return;
  addButton.addEventListener("click", () => {
    const tbody = container.querySelector("tbody");
    const rows = tbody.querySelectorAll("tr");
    if (!rows.length) return;
    const clone = rows[rows.length - 1].cloneNode(true);
    const index = rows.length;
    clone.querySelectorAll("[name]").forEach((field) => {
      field.name = field.name.replace(/_\d+$/, `_${index}`);
      if (field.type === "checkbox") field.checked = false;
      else if (field.tagName === "SELECT") field.selectedIndex = 0;
      else field.value = field.dataset.defaultValue || "";
    });
    clone.querySelectorAll(".ingredient-search").forEach((input) => {
      input.value = "";
      input.setAttribute("aria-expanded", "false");
    });
    clone.querySelectorAll(".ingredient-options").forEach((menu) => {
      menu.hidden = true;
    });
    clone.querySelectorAll(".ingredient-option").forEach((option) => {
      option.hidden = false;
    });
    clone.querySelectorAll(".ingredient-empty, .ingredient-more").forEach((note) => {
      note.hidden = true;
    });
    tbody.appendChild(clone);
  });
});

document.querySelectorAll("[data-drop-zone]").forEach((zone) => {
  const input = zone.querySelector("[data-file-input]");
  const label = zone.querySelector("[data-file-name]");
  if (!input) return;
  const updateLabel = () => {
    if (label && input.files.length) label.textContent = input.files[0].name;
  };
  ["dragenter", "dragover"].forEach((type) => {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((type) => {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.remove("dragging");
    });
  });
  zone.addEventListener("drop", (event) => {
    if (event.dataTransfer.files.length) {
      input.files = event.dataTransfer.files;
      updateLabel();
    }
  });
  input.addEventListener("change", updateLabel);
});

const sidebarToggle = document.querySelector("[data-sidebar-toggle]");
sidebarToggle?.addEventListener("click", () => {
  const open = document.body.classList.toggle("sidebar-open");
  sidebarToggle.setAttribute("aria-expanded", String(open));
});

document.querySelectorAll(".sidebar a").forEach((link) => {
  link.addEventListener("click", () => {
    document.body.classList.remove("sidebar-open");
    sidebarToggle?.setAttribute("aria-expanded", "false");
  });
});

const batchForm = document.querySelector("[data-batch-form]");
if (batchForm) {
  const productionDate = batchForm.elements.namedItem("production_date");
  const mashStart = batchForm.elements.namedItem("mash_start_at");
  const wort = batchForm.elements.namedItem("wort_at");
  const productionEnd = batchForm.elements.namedItem("production_end_at");
  let wortManual = Boolean(wort.value);
  let endManual = Boolean(productionEnd.value);

  const toLocalInputValue = (date) => {
    const pad = (value) => String(value).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
  };

  const updateBatchTimes = () => {
    if (!mashStart.value) {
      if (!wortManual) wort.value = "";
      if (!endManual) productionEnd.value = "";
      return;
    }
    const start = new Date(mashStart.value);
    if (Number.isNaN(start.getTime())) return;
    if (!wortManual) {
      wort.value = toLocalInputValue(new Date(start.getTime() + 60 * 60 * 1000));
    }
    if (!endManual) {
      productionEnd.value = toLocalInputValue(new Date(start.getTime() + 8 * 60 * 60 * 1000));
    }
  };

  mashStart.addEventListener("input", updateBatchTimes);
  mashStart.addEventListener("change", updateBatchTimes);
  wort.addEventListener("input", () => {
    wortManual = true;
  });
  productionEnd.addEventListener("input", () => {
    endManual = true;
  });
  productionDate.addEventListener("change", () => {
    if (!productionDate.value || !mashStart.value.includes("T")) return;
    mashStart.value = `${productionDate.value}T${mashStart.value.split("T")[1]}`;
    updateBatchTimes();
  });
  updateBatchTimes();
}

const bottlingForm = document.querySelector("[data-bottling-form]");
if (bottlingForm) {
  const packaging = bottlingForm.querySelector("[data-packaging-select]");
  const quantity = bottlingForm.querySelector("[data-bottling-quantity]");
  const volume = bottlingForm.querySelector("[data-bottling-volume]");
  const sugar = bottlingForm.querySelector("[data-sugar-quantity]");
  const yeast = bottlingForm.querySelector("[data-yeast-quantity]");
  const hergisting = bottlingForm.querySelector("[data-hergisting]");
  const hergistingFields = bottlingForm.querySelector("[data-hergisting-fields]");
  const bottleFields = [...bottlingForm.querySelectorAll("[data-bottle-fields]")];
  let sugarManual = false;
  let yeastManual = false;

  const inputNumber = (value) => String(Number(value.toFixed(3)));
  const updateBottling = () => {
    const option = packaging.options[packaging.selectedIndex];
    const unitVolume = Number(option?.dataset.unitVolume || 0);
    const calculated = unitVolume * Number(quantity.value || 0);
    volume.value = calculated > 0 ? inputNumber(calculated) : "";
    if (!sugarManual) sugar.value = calculated > 0 ? inputNumber(calculated * 8) : "";
    if (!yeastManual) yeast.value = calculated > 0 ? inputNumber((calculated * 25) / 500) : "";
    hergistingFields.hidden = !hergisting.checked;
    bottleFields.forEach((field) => {
      field.closest("label").hidden = !packaging.value.startsWith("FLES");
    });
  };

  packaging.addEventListener("change", updateBottling);
  quantity.addEventListener("input", updateBottling);
  hergisting.addEventListener("change", updateBottling);
  sugar.addEventListener("input", () => {
    sugarManual = true;
  });
  yeast.addEventListener("input", () => {
    yeastManual = true;
  });
  updateBottling();
}

const setupWarehouseFilter = (form, targetName) => {
  const batchSelect = form.querySelector('select[name="batch_id"]');
  const targetSelect = form.querySelector(`select[name="${targetName}"]`);
  if (!batchSelect || !targetSelect) return;
  const update = () => {
    const warehouseId = batchSelect.selectedOptions[0]?.dataset.warehouseId || "";
    let selectedDisabled = false;
    [...targetSelect.options].forEach((option) => {
      if (!option.value) return;
      const disabled = Boolean(warehouseId && option.dataset.warehouseId !== warehouseId);
      option.hidden = disabled;
      option.disabled = disabled;
      if (disabled && option.selected) selectedDisabled = true;
    });
    if (selectedDisabled) targetSelect.value = "";
  };
  batchSelect.addEventListener("change", update);
  update();
};

document.querySelectorAll("[data-bottling-form], [data-bulk-form]").forEach((form) => {
  setupWarehouseFilter(form, "storage_location_id");
});
document.querySelectorAll("[data-transfer-form]").forEach((form) => {
  setupWarehouseFilter(form, "to_fermenter_id");
});
