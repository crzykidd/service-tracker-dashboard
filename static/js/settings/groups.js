/*
 * Settings -> Groups (design 9.3): the staging dialog and the delete toggle.
 *
 * Every group's values live in hidden inputs inside the one #groups-form (so Save stays
 * all-or-nothing). The Edit dialog (#group-modal, inside that form) has unnamed inputs:
 * Apply copies them into the card's hidden inputs and redraws the card, then tells the
 * unsaved guard with a `change` on the form. Nothing is sent until the save bar's Save.
 * "Add group" stages into the new-name / new-icon / new-priority inputs (one new group
 * per save, as the route allows); once staged the button reads "Edit new group".
 * Reordering: each card has a handle. Mouse drag uses native HTML5 drag and drop; touch and
 * pen use pointer events on the same handle (HTML5 DnD does not fire on touch screens); the
 * keyboard (Arrow Up/Down on the focused handle) and the kebab's Move up / Move down are the
 * accessible path. Any move renumbers the live cards 10, 20, 30, ... in the hidden priority
 * inputs and tells the unsaved guard; nothing is saved until Save changes.
 * A re-render after a failed save puts data-group-id on the dialog; it is filled from
 * that card (with its error text) and opened by nav.js.
 */
(function () {
  'use strict';

  var ui = (window.STDSettings || {}).ui || {};
  var dlg = document.getElementById('group-modal');
  var form = document.getElementById('groups-form');
  if (!dlg || !form) { return; }

  var nameIn = document.getElementById('group-modal-name');
  var iconIn = document.getElementById('group-modal-icon');
  var prioIn = document.getElementById('group-modal-priority');
  var errBox = document.getElementById('group-modal-errors');
  var title = document.getElementById('group-modal-title');
  var addBtn = document.querySelector('[data-group-add]');
  var current = null;   // 'new' or a group id (string) while the dialog is filled

  function rowOf(id) { return form.querySelector('[data-group-row="' + id + '"]'); }
  function hidden(row, suffix, isNew) {
    var key = isNew ? 'new-' + suffix : 'group-' + row.getAttribute('data-group-row') + '-' + suffix;
    return row.querySelector('input[type=hidden][name="' + key + '"]');
  }
  function changed() { form.dispatchEvent(new Event('change', { bubbles: true })); }

  function redraw(row, isNew) {
    var name = hidden(row, 'name', isNew).value;
    var icon = hidden(row, 'icon', isNew).value;
    var prio = hidden(row, 'priority', isNew).value;
    row.querySelector('[data-group-name-text]').textContent = name;
    row.querySelector('[data-group-icon-text]').textContent = icon;
    row.querySelector('[data-group-priority-text]').textContent = prio !== '' ? 'Priority ' + prio : 'No priority';
    var handle = row.querySelector('[data-group-handle]');
    if (handle) { handle.setAttribute('aria-label', 'Reorder ' + name + '. Press Arrow Up or Arrow Down to move it.'); }
  }

  function refreshAdd() {
    var row = rowOf('new');
    var staged = !!(row && hidden(row, 'name', true).value);
    if (row) { row.hidden = !staged; }
    if (addBtn) { addBtn.textContent = staged ? 'Edit new group' : '+ Add group'; }
    var empty = document.getElementById('group-empty');
    if (empty) { empty.hidden = staged || form.querySelectorAll('[data-group-row]:not([data-group-row="new"])').length > 0; }
  }

  function show(errors) {
    errBox.textContent = errors.join(' ');
    errBox.hidden = errors.length === 0;
    nameIn.setAttribute('aria-invalid', errors.length ? 'true' : 'false');
  }

  function fill(id) {
    var isNew = id === 'new';
    var row = rowOf(id);
    if (!row) { return false; }
    current = id;
    nameIn.value = hidden(row, 'name', isNew).value;
    iconIn.value = hidden(row, 'icon', isNew).value;
    prioIn.value = hidden(row, 'priority', isNew).value;
    var staged = isNew && nameIn.value !== '';
    title.textContent = isNew ? (staged ? 'Edit new group' : 'Add group') : 'Edit group';
    var errors = Array.prototype.map.call(row.querySelectorAll('[data-group-error]'), function (e) { return e.textContent.trim(); });
    show(errors);
    return true;
  }

  function open(id, opener) {
    if (fill(id) && ui.openModal) { ui.openModal(dlg, opener); }
  }

  function apply() {
    var name = nameIn.value.trim();
    if (!name) { show(['A name is required.']); nameIn.focus(); return; }
    var isNew = current === 'new';
    var row = rowOf(current);
    if (!row) { return; }
    hidden(row, 'name', isNew).value = name;
    hidden(row, 'icon', isNew).value = iconIn.value.trim();
    hidden(row, 'priority', isNew).value = prioIn.value.trim();
    row.querySelectorAll('[data-group-error]').forEach(function (e) { e.remove(); });
    redraw(row, isNew);
    refreshAdd();
    changed();
    dlg.close();
  }

  document.addEventListener('click', function (event) {
    var edit = event.target.closest('[data-group-edit]');
    if (edit) { open(edit.getAttribute('data-group-edit'), edit); return; }
    var add = event.target.closest('[data-group-add]');
    if (add) { open('new', add); return; }
    if (event.target.closest('[data-group-apply]')) { apply(); return; }

    var discard = event.target.closest('[data-group-new-discard]');
    if (discard) {
      var nrow = rowOf('new');
      ['name', 'icon', 'priority'].forEach(function (s) { hidden(nrow, s, true).value = ''; });
      nrow.querySelectorAll('[data-group-error]').forEach(function (e) { e.remove(); });
      refreshAdd();
      changed();
      return;
    }

    // Delete / Undo: the delete happens on Save, so there is no confirm.
    var toggle = event.target.closest('[data-group-delete-toggle]');
    if (!toggle) { return; }
    var row = toggle.closest('[data-group-row]');
    var flag = row.querySelector('input[type=hidden][name$="-delete"]');
    var marked = flag.value !== '1';
    flag.value = marked ? '1' : '0';
    row.classList.toggle('opacity-50', marked);
    row.querySelector('[data-group-name-text]').classList.toggle('line-through', marked);
    row.querySelector('[data-group-deleted-tag]').hidden = !marked;
    row.querySelector('[data-group-undo]').hidden = !marked;
    row.querySelectorAll('[data-group-live]').forEach(function (el) { el.hidden = marked; });
    changed();
  });

  // Enter in the dialog applies it (there is no <form> to submit).
  dlg.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && event.target.tagName === 'INPUT') {
      event.preventDefault();
      apply();
    }
  });

  // ---- Reordering -------------------------------------------------------------------------
  var list = document.getElementById('group-list');
  var live = document.getElementById('group-live');
  var dragging = null;  // the row being dragged (mouse or touch)
  var dropRow = null, dropAfter = false;

  // Stored cards, in page order (the staged new card is never part of the order).
  function rows() { return Array.prototype.slice.call(form.querySelectorAll('[data-group-row]:not([data-group-row="new"])')); }
  function isLive(row) { return !row.hasAttribute('data-group-deleted') && hidden(row, 'delete', false).value !== '1'; }
  function nameOf(row) { return hidden(row, 'name', false).value; }
  function announce(text) { if (live) { live.textContent = ''; live.textContent = text; } }

  function renumber() {
    var n = 0;
    rows().forEach(function (row) {
      if (!isLive(row)) { return; }   // a group marked for deletion neither takes a number nor blocks one
      n += 10;
      hidden(row, 'priority', false).value = String(n);
      redraw(row, false);
    });
  }

  function moveTo(row, ref, after) {
    if (!ref || ref === row) { return false; }
    var before = rows().indexOf(row);
    list.insertBefore(row, after ? ref.nextSibling : ref);
    if (rows().indexOf(row) === before) { return false; }
    renumber();
    changed();
    return true;
  }

  function step(row, dir) {   // the nearest live neighbour in that direction, skipping deleted cards
    var all = rows();
    var i = all.indexOf(row) + dir;
    while (i >= 0 && i < all.length && !isLive(all[i])) { i += dir; }
    return all[i] || null;
  }

  function nudge(row, dir) {
    var ref = step(row, dir);
    if (!ref) { announce(nameOf(row) + ' is already ' + (dir < 0 ? 'first' : 'last') + '.'); return false; }
    moveTo(row, ref, dir > 0);
    var live_rows = rows().filter(isLive);
    announce(nameOf(row) + ' moved to position ' + (live_rows.indexOf(row) + 1) + ' of ' + live_rows.length + '.');
    return true;
  }

  function clearDrop() {
    if (dropRow) { dropRow.classList.remove('group-drop-before', 'group-drop-after'); }
    dropRow = null;
  }
  function markDrop(target, clientY) {
    clearDrop();
    var row = target && target.closest ? target.closest('[data-group-row]') : null;
    if (!row || row === dragging || row.getAttribute('data-group-row') === 'new' || !isLive(row)) { return; }
    var box = row.getBoundingClientRect();
    dropRow = row;
    dropAfter = clientY > box.top + box.height / 2;
    row.classList.add(dropAfter ? 'group-drop-after' : 'group-drop-before');
  }
  function finishDrag() {
    var row = dragging, ref = dropRow, after = dropAfter;
    clearDrop();
    if (row) { row.classList.remove('group-dragging'); }
    dragging = null;
    if (row && ref && moveTo(row, ref, after)) {
      var live_rows = rows().filter(isLive);
      announce(nameOf(row) + ' moved to position ' + (live_rows.indexOf(row) + 1) + ' of ' + live_rows.length + '.');
    }
  }

  // Mouse: native drag and drop, started from the handle only.
  list.addEventListener('dragstart', function (event) {
    var handle = event.target.closest && event.target.closest('[data-group-handle]');
    if (!handle) { return; }
    dragging = handle.closest('[data-group-row]');
    dragging.classList.add('group-dragging');
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', nameOf(dragging));   // Firefox needs data to start a drag
    if (event.dataTransfer.setDragImage) { event.dataTransfer.setDragImage(dragging, 16, 16); }
  });
  list.addEventListener('dragover', function (event) {
    if (!dragging) { return; }
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    markDrop(event.target, event.clientY);
  });
  list.addEventListener('drop', function (event) { if (dragging) { event.preventDefault(); finishDrag(); } });
  list.addEventListener('dragend', function () { if (dragging) { clearDrop(); dragging.classList.remove('group-dragging'); dragging = null; } });

  // Touch and pen: pointer events on the handle (its CSS sets touch-action: none, and the
  // browser's native drag is cancelled so the two paths never both run).
  list.addEventListener('pointerdown', function (event) {
    if (event.pointerType === 'mouse') { return; }
    var handle = event.target.closest && event.target.closest('[data-group-handle]');
    if (!handle) { return; }
    event.preventDefault();
    dragging = handle.closest('[data-group-row]');
    dragging.classList.add('group-dragging');
    handle.setPointerCapture(event.pointerId);
  });
  list.addEventListener('pointermove', function (event) {
    if (!dragging || event.pointerType === 'mouse') { return; }
    markDrop(document.elementFromPoint(event.clientX, event.clientY), event.clientY);
  });
  list.addEventListener('pointerup', function (event) { if (dragging && event.pointerType !== 'mouse') { finishDrag(); } });
  list.addEventListener('pointercancel', function (event) {
    if (dragging && event.pointerType !== 'mouse') { clearDrop(); dragging.classList.remove('group-dragging'); dragging = null; }
  });

  // Keyboard: Arrow Up / Down on the focused handle. The handle is re-focused because
  // moving a node in the DOM can drop focus in some browsers.
  list.addEventListener('keydown', function (event) {
    var handle = event.target.closest && event.target.closest('[data-group-handle]');
    if (!handle || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) { return; }
    event.preventDefault();
    nudge(handle.closest('[data-group-row]'), event.key === 'ArrowUp' ? -1 : 1);
    handle.focus();
  });

  // Kebab: Move up / Move down (the menu closes before this runs, see ui.js).
  document.addEventListener('click', function (event) {
    var item = event.target.closest('[data-group-move]');
    if (!item) { return; }
    var row = item.closest('[data-group-row]');
    nudge(row, item.getAttribute('data-group-move') === 'up' ? -1 : 1);
    var handle = row.querySelector('[data-group-handle]');
    if (handle && !handle.hidden) { handle.focus(); }
  });

  refreshAdd();

  // Re-render after a failed save: nav.js opens the dialog; fill it from the named row.
  var preset = dlg.getAttribute('data-group-id');
  if (preset && fill(preset)) {
    if (nameIn.focus) { nameIn.focus(); }
  }
})();
