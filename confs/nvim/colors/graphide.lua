-- Graphide: the desktop's theme in the editor. Colour only what is worth
-- seeing at a glance (strings, constants, definitions; comments in the muted
-- italic the brand uses for words about the content) and set the rest in the
-- text ink. The teal marks the live thing: the cursor, its line number, the
-- current match.
-- The palette is written by home-manager (term/tui/vim.nix) from the shell's.
local found, p = pcall(require, "graphide.palette")
if not found then
	return
end

vim.opt.termguicolors = true
vim.opt.background = p.dark and "dark" or "light"
vim.cmd("highlight clear")
if vim.fn.exists("syntax_on") == 1 then
	vim.cmd("syntax reset")
end
vim.g.colors_name = "graphide"

local ink = { fg = p.text }

local highlights = {
	Normal = { fg = p.text, bg = p.page },
	NormalNC = { fg = p.text, bg = p.page },
	NormalFloat = { fg = p.text, bg = p.raised },
	FloatBorder = { fg = p.rule, bg = p.raised },
	FloatTitle = { fg = p.text, bg = p.raised },
	WinSeparator = { fg = p.rule },
	Cursor = { fg = p.onAccent, bg = p.accent },
	CursorLine = { bg = p.raised },
	CursorColumn = { bg = p.raised },
	ColorColumn = { bg = p.raised },
	LineNr = { fg = p.muted },
	CursorLineNr = { fg = p.link },
	SignColumn = { fg = p.muted, bg = p.page },
	FoldColumn = { fg = p.muted, bg = p.page },
	Folded = { fg = p.muted, bg = p.raised },
	NonText = { fg = p.grey },
	Whitespace = { fg = p.secondary },
	EndOfBuffer = { fg = p.page },
	Visual = { bg = p.secondary },
	Search = { fg = p.text, bg = p.secondary, underline = true, sp = p.link },
	IncSearch = { fg = p.onAccent, bg = p.accent },
	CurSearch = { fg = p.onAccent, bg = p.accent },
	Substitute = { fg = p.onAccent, bg = p.accent },
	MatchParen = { fg = p.link, bold = true },
	Pmenu = { fg = p.text, bg = p.raised },
	PmenuSel = { fg = p.text, bg = p.secondary },
	PmenuMatch = { fg = p.link },
	PmenuSbar = { bg = p.raised },
	PmenuThumb = { bg = p.rule },
	StatusLine = { fg = p.text, bg = p.raised },
	StatusLineNC = { fg = p.muted, bg = p.raised },
	TabLine = { fg = p.muted, bg = p.raised },
	TabLineFill = { bg = p.raised },
	TabLineSel = { fg = p.text, bg = p.page },
	WinBar = { fg = p.text, bg = p.page },
	WinBarNC = { fg = p.muted, bg = p.page },
	Title = { fg = p.text, bold = true },
	Directory = { fg = p.blue },
	MoreMsg = { fg = p.muted },
	Question = { fg = p.muted },
	ModeMsg = { fg = p.muted },
	ErrorMsg = { fg = p.error },
	WarningMsg = { fg = p.warning },

	Comment = { fg = p.muted, italic = true },
	String = { fg = p.green },
	Character = { fg = p.green },
	Constant = { fg = p.magenta },
	Number = { fg = p.magenta },
	Boolean = { fg = p.magenta },
	Float = { fg = p.magenta },
	Function = { fg = p.blue },
	Identifier = ink,
	Statement = ink,
	Keyword = ink,
	Operator = ink,
	PreProc = ink,
	Type = ink,
	Special = ink,
	Delimiter = { fg = p.muted },
	Underlined = { fg = p.link, underline = true },
	Ignore = { fg = p.grey },
	Error = { fg = p.error },
	Todo = { fg = p.warning, italic = true },

	-- Tree-sitter calls a definition @function and a use @function.call.
	["@function.call"] = ink,
	["@function.method.call"] = ink,
	["@function.builtin"] = ink,
	["@constructor"] = ink,
	["@type.definition"] = { fg = p.blue },
	["@variable"] = ink,
	["@variable.builtin"] = ink,
	["@variable.parameter"] = ink,
	["@variable.member"] = ink,
	["@property"] = ink,
	["@module"] = ink,
	["@punctuation"] = { fg = p.muted },
	["@string.escape"] = { fg = p.brightGreen },
	["@string.special"] = { fg = p.green },
	["@comment.todo"] = { fg = p.warning, italic = true },
	["@comment.error"] = { fg = p.error, italic = true },
	["@comment.warning"] = { fg = p.warning, italic = true },
	["@comment.note"] = { fg = p.muted, italic = true, bold = true },
	["@markup.heading"] = { fg = p.text, bold = true },
	["@markup.strong"] = { bold = true },
	["@markup.italic"] = { italic = true },
	["@markup.strikethrough"] = { strikethrough = true },
	["@markup.raw"] = { fg = p.green },
	["@markup.link.url"] = { fg = p.link, underline = true },
	["@markup.list"] = { fg = p.muted },
	-- Language servers mark every function the same; only its declaration is a definition.
	["@lsp.type.function"] = ink,
	["@lsp.type.method"] = ink,
	["@lsp.typemod.function.declaration"] = { fg = p.blue },
	["@lsp.typemod.method.declaration"] = { fg = p.blue },

	Added = { fg = p.green },
	Changed = { fg = p.blue },
	Removed = { fg = p.red },
	DiffAdd = { bg = p.addBg },
	DiffChange = { bg = p.changeBg },
	DiffText = { bg = p.textBg },
	DiffDelete = { fg = p.red, bg = p.deleteBg },
	["@diff.plus"] = { fg = p.green },
	["@diff.minus"] = { fg = p.red },
	["@diff.delta"] = { fg = p.blue },
	GitSignsAdd = { fg = p.green },
	GitSignsChange = { fg = p.blue },
	GitSignsDelete = { fg = p.red },

	TelescopeBorder = { fg = p.rule },
	TelescopeSelection = { bg = p.secondary },
	TelescopeMatching = { fg = p.link },
	WhichKey = { fg = p.link },
	WhichKeyGroup = ink,
	WhichKeyDesc = ink,
	WhichKeySeparator = { fg = p.muted },
	IblIndent = { fg = p.secondary },
	IblScope = { fg = p.rule },
}

for name, color in pairs({ Error = p.error, Warn = p.warning, Info = p.muted, Hint = p.muted, Ok = p.good }) do
	highlights["Diagnostic" .. name] = { fg = color }
	highlights["DiagnosticVirtualText" .. name] = { fg = color, italic = true }
	highlights["DiagnosticUnderline" .. name] = { sp = color, undercurl = true }
end
for name, color in pairs({ Bad = p.error, Cap = p.muted, Rare = p.muted, Local = p.muted }) do
	highlights["Spell" .. name] = { sp = color, undercurl = true }
end
for name, attributes in pairs(highlights) do
	vim.api.nvim_set_hl(0, name, attributes)
end

for index, color in ipairs(p.ansi) do
	vim.g["terminal_color_" .. (index - 1)] = color
end
