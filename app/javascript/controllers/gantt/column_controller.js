import { Controller } from "@hotwired/stimulus"

const WIDTH_STORAGE_PREFIX = "redmine-gantt-column-width:"
const MAX_COLUMN_WIDTH = 2000

export default class extends Controller {
  static values = {
    minWidth: Number,
    column: String,
    // Local value
    mobileMode: { type: Boolean, default: false }
  }

  #$element = null
  #resizeHandle = null
  #fitListener = null

  initialize() {
    this.$ = window.jQuery
  }

  connect() {
    this.#$element = this.$(this.element)
    this.mobileModeValue = this.#isMobile()
    this.#setupResizable()
    this.#restoreWidth()
    this.#resizeHandle = this.element.querySelector(".ui-resizable-e")
    this.#fitListener = () => this.#fitWidth()
    this.#resizeHandle?.addEventListener("dblclick", this.#fitListener)
    this.#dispatchResizeColumn()
  }

  disconnect() {
    this.#resizeHandle?.removeEventListener("dblclick", this.#fitListener)
    this.#resizeHandle = null
    this.#fitListener = null
    this.#$element?.resizable("destroy")
    this.#$element = null
  }

  handleWindowResize(_event) {
    this.mobileModeValue = this.#isMobile()

    this.#dispatchResizeColumn()
  }

  mobileModeValueChanged(current, old) {
    if (current == old) return

    if (this.mobileModeValue) {
      this.#$element?.resizable("disable")
    } else {
      this.#$element?.resizable("enable")
    }
  }

  #setupResizable() {
    const options = {
      handles: "e",
      minWidth: this.minWidthValue,
      maxWidth: MAX_COLUMN_WIDTH,
      disabled: this.mobileModeValue,
      zIndex: 30,
      alsoResize: this.#companionSelector(),
      create: () => {
        this.$(".ui-resizable-e").css("cursor", "ew-resize")
      },
      stop: () => {
        this.#saveWidth(this.#$element.width())
      }
    }

    this.#$element
      .resizable(options)
      .on("resize", (event) => {
        event.stopPropagation()
        this.#dispatchResizeColumn()
      })
  }

  #companionSelector() {
    return [
      `.gantt_${this.columnValue}_container`,
      `.gantt_${this.columnValue}_container > .gantt_hdr`
    ].join(",")
  }

  #storageKey() {
    return `${WIDTH_STORAGE_PREFIX}${this.columnValue}`
  }

  #restoreWidth() {
    try {
      const stored = window.localStorage.getItem(this.#storageKey())
      if (!stored || !/^\d{1,4}$/.test(stored)) return

      const width = Number(stored)
      if (width >= this.minWidthValue && width <= MAX_COLUMN_WIDTH) {
        this.#applyWidth(width)
      }
    } catch (_error) {
      // Browser storage is optional; the chart remains usable without it.
    }
  }

  #saveWidth(width) {
    if (!Number.isFinite(width)) return

    const roundedWidth = Math.round(width)
    if (roundedWidth < this.minWidthValue || roundedWidth > MAX_COLUMN_WIDTH) return

    try {
      window.localStorage.setItem(this.#storageKey(), String(roundedWidth))
    } catch (_error) {
      // Browser storage is optional; the current resize still takes effect.
    }
  }

  #applyWidth(width) {
    const previous = this.#$element.width()
    const difference = width - previous
    this.#$element.width(width)
    this.$(this.#companionSelector()).each((_, element) => {
      const companion = this.$(element)
      companion.width(companion.width() + difference)
    })
    this.#dispatchResizeColumn()
  }

  #fitWidth() {
    const selector = this.columnValue === "subjects"
      ? ".gantt_subjects form > div"
      : ".gantt_selected_column_content > div, .gantt_hdr_selected_column_name"
    const rows = Array.from(this.element.querySelectorAll(selector))
      .filter((row) => row.getClientRects().length > 0)
    if (rows.length === 0) return

    let width = this.minWidthValue
    const originalSizes = rows.map((row) => [row.style.width, row.style.inlineSize])
    rows.forEach((row) => {
      row.style.width = "max-content"
      row.style.inlineSize = "max-content"
    })
    try {
      rows.forEach((row) => {
        const indent = Number.parseFloat(window.getComputedStyle(row).insetInlineStart) || 0
        width = Math.max(width, Math.ceil(row.getBoundingClientRect().width + indent + 20))
      })
    } finally {
      rows.forEach((row, index) => {
        row.style.width = originalSizes[index][0]
        row.style.inlineSize = originalSizes[index][1]
      })
    }

    width = Math.min(width, MAX_COLUMN_WIDTH)
    this.#applyWidth(width)
    this.#saveWidth(width)
  }

  #dispatchResizeColumn() {
    if (!this.#$element) return

    this.dispatch(`resize-column-${this.columnValue}`, { detail: { width: this.#$element.width() } })
  }

  #isMobile() {
    return !!(typeof window.isMobile === "function" && window.isMobile())
  }
}
