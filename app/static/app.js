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

const beerSelect = document.querySelector("[data-beer-select]");
const basislijstSelect = document.querySelector("[data-basislijst-select]");
const basislijstOptions = basislijstSelect
  ? [...basislijstSelect.options].map((option) => ({
      value: option.value,
      label: option.textContent,
      beerId: option.dataset.beerId,
    }))
  : [];
const updateBasislijstOptions = () => {
  if (!beerSelect || !basislijstSelect) return;
  const selectedVersion = basislijstSelect.value;
  const matchingOptions = basislijstOptions.filter(
    (option) => !beerSelect.value || option.beerId === beerSelect.value,
  );
  basislijstSelect.innerHTML = "";
  matchingOptions.forEach((option) => {
    const element = document.createElement("option");
    element.value = option.value;
    element.textContent = option.label;
    basislijstSelect.appendChild(element);
  });
  if (!matchingOptions.length) {
    const emptyOption = document.createElement("option");
    emptyOption.value = "";
    emptyOption.textContent = "Geen actieve basislijstversie";
    basislijstSelect.appendChild(emptyOption);
  }
  const selectedOption = matchingOptions.find((option) => option.value === selectedVersion);
  basislijstSelect.value = (selectedOption || matchingOptions[0])?.value || "";
};
beerSelect?.addEventListener("change", updateBasislijstOptions);
updateBasislijstOptions();
