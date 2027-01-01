-- How do I get around the rule files, and how does a save reach markdown.toml?
--
-- `review/nvim.py` sources this for one session, on top of the normal Neovim config, which it
-- does not change. Everything here is local to the buffers of the files that script wrote.

local dir = vim.env.FORMAT_REVIEW_DIR
local python, script = vim.env.FORMAT_REVIEW_PYTHON, vim.env.FORMAT_REVIEW_SCRIPT
local ns = vim.api.nvim_create_namespace 'format_review'
local group = vim.api.nvim_create_augroup('format_review', {})

-- The status line of a rule file: the keys, then [+] while a change is not saved, and how far down
-- the page is. Under 90 columns, the width `:Render` holds a page to. `%<` is where a narrower
-- window cuts it: Neovim would cut at the start, which takes the first key off.
local STATUS = '  Enter tick/open   ]r [r next/prev rule   ]u undecided   BS list   :w apply   g? help%<%=%m %P '
local LEGEND = {
  ' Enter      on a rule: open it',
  '            on a box: tick or untick it, and save',
  '            on a file path: open that file at that line',
  ' ]r  [r     next rule, previous rule',
  ' ]u         next rule not decided yet',
  ' Backspace  back to the list of rules',
  ' :w         save, which applies what you changed:',
  '            a box, the reason, a setting, the sample',
  ' :Render    draw the page as rendered Markdown',
  ' g?         this legend',
  '',
  ' In a rule: tick "on" to turn it on in markdown.toml,',
  ' tick "off" to record that you decided against it,',
  ' untick both to make it undecided again.',
  '',
  ' q or Esc closes this.',
}

-- One above an extmark's default, so whitespace marks show on top of their line's color.
local OVER_LINE = 4097

local function ours(buf)
  local name = vim.api.nvim_buf_get_name(buf)
  return vim.startswith(name, dir .. '/') and name:match '%.md$' ~= nil
end

--- The rules in list order and the ones not decided, as nvim.py last wrote them.
local function status()
  local ok, data = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(dir .. '/status.json'), '\n'))
  end)
  return ok and data or { order = {}, undecided = {} }
end

local function file(code)
  return dir .. '/' .. code .. '.md'
end

local function open(path)
  vim.cmd.edit(vim.fn.fnameescape(path))
end

--- Colors the lines of every ```diff block, and makes the whitespace a rule removes visible:
--- a trailing space or a tab changes nothing you can see otherwise.
---
--- Only the text is colored, not the whole line (`line_hl_group`): under `:Render` that ran past
--- the box drawn around the block, to the edge of the window.
local function paint(buf)
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  local fence
  for row, line in ipairs(vim.api.nvim_buf_get_lines(buf, 0, -1, false)) do
    if not fence then
      fence = line:match '^(```+)diff$'
    elseif line == fence then
      fence = nil
    else
      local sign = line:sub(1, 1)
      local hl = sign == '+' and 'DiffAdd' or sign == '-' and 'DiffDelete' or sign == '\\' and 'Comment' or nil
      if hl then
        vim.api.nvim_buf_set_extmark(buf, ns, row - 1, 0, { end_col = #line, hl_group = hl })
        local from = 2
        while true do
          local s, e = line:find('\t+', from)
          if not s then break end
          vim.api.nvim_buf_set_extmark(buf, ns, row - 1, s - 1, { end_col = e, hl_group = 'DiffText', priority = OVER_LINE })
          from = e + 1
        end
        local s = line:find '%s+$'
        if s and s > 1 then
          vim.api.nvim_buf_set_extmark(buf, ns, row - 1, s - 1, { end_col = #line, hl_group = 'DiffText', priority = OVER_LINE })
        end
      end
    end
  end
end

--- Moves `by` rules along the list, to the next undecided one when asked.
local function step(by, undecided_only)
  local state = status()
  local order, at = state.order, 0
  local here = vim.fn.expand '%:t:r'
  for i, code in ipairs(order) do
    if code == here then at = i end
  end
  for _ = 1, #order do
    at = (at + by - 1) % #order + 1
    if not undecided_only or vim.tbl_contains(state.undecided, order[at]) then
      return open(file(order[at]))
    end
  end
  vim.api.nvim_echo({ { 'Every rule is decided.', 'MoreMsg' } }, false, {})
end

local function legend()
  local buf = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, LEGEND)
  vim.bo[buf].modifiable = false
  local width, height = 60, #LEGEND
  local win = vim.api.nvim_open_win(buf, true, {
    relative = 'editor',
    width = width,
    height = height,
    row = math.max(0, math.floor((vim.o.lines - height) / 2)),
    col = math.max(0, math.floor((vim.o.columns - width) / 2)),
    style = 'minimal',
    border = 'rounded',
    title = ' Keys ',
  })
  for _, key in ipairs { 'q', '<Esc>', 'g?' } do
    vim.keymap.set('n', key, function()
      pcall(vim.api.nvim_win_close, win, true)
    end, { buffer = buf, nowait = true })
  end
end

--- Enter does the obvious thing for the line it is on.
local function enter()
  local line = vim.api.nvim_get_current_line()
  local row = vim.api.nvim_win_get_cursor(0)[1]

  local mark, label = line:match '^%- %[(.)%] (%S+)'
  if mark then
    local ticking = mark == ' '
    vim.api.nvim_buf_set_lines(0, row - 1, row, false, { (line:gsub('^%- %[.%]', ticking and '- [x]' or '- [ ]', 1)) })
    -- "on" and "off" exclude each other: ticking one unticks the other.
    local other = ({ on = 'off', off = 'on' })[label]
    if ticking and other then
      for i, text in ipairs(vim.api.nvim_buf_get_lines(0, 0, 30, false)) do
        if text:match('^%- %[[xX]%] ' .. other .. '$') then
          vim.api.nvim_buf_set_lines(0, i - 1, i, false, { '- [ ] ' .. other })
        end
      end
    end
    vim.cmd 'silent write'
    return
  end

  -- An example from a repo: "- ~/path/to/file.md:12 · message". Only at the start of a list item,
  -- so a URL with a port in rumdl's documentation is not taken for a file and a line.
  local path, lnum = line:match '^%- (~?/.-):(%d+) · '
  if path then
    -- Not `expand()`: it would also rewrite a `%` or a `#` in the path.
    open(vim.fs.normalize(path))
    pcall(vim.api.nvim_win_set_cursor, 0, { tonumber(lnum), 0 })
    return
  end

  -- A rule named on the line: the one under the cursor if there is one, else the first.
  local here = vim.fn.expand '%:t:r'
  local candidates = { vim.fn.expand('<cWORD>'):upper():match 'MD%d%d%d' }
  for code in line:upper():gmatch 'MD%d%d%d' do
    table.insert(candidates, code)
  end
  for _, code in ipairs(candidates) do
    if code ~= here and vim.uv.fs_stat(file(code)) then
      return open(file(code))
    end
  end
  vim.cmd 'normal! +'
end

local function attach(buf)
  local function map(lhs, rhs, desc)
    vim.keymap.set('n', lhs, rhs, { buffer = buf, desc = desc, nowait = true })
  end
  map('<CR>', enter, 'Tick the box, or open what is on this line')
  map(']r', function() step(1) end, 'Next rule')
  map('[r', function() step(-1) end, 'Previous rule')
  map(']u', function() step(1, true) end, 'Next rule not decided')
  map('<BS>', function() open(dir .. '/index.md') end, 'Back to the list of rules')
  map('g?', legend, 'Keys for the rule files')
  paint(buf)
end

vim.api.nvim_create_autocmd('BufReadPost', {
  group = group,
  callback = function(args)
    if ours(args.buf) then attach(args.buf) end
  end,
})

--- Puts the keys at the bottom of the current window. `[0]` ties them to the file as well as the
--- window, so another file opened there, such as one from an example, gets the normal status line.
local function show_keys()
  vim.wo[0][0].statusline = STATUS
end

vim.api.nvim_create_autocmd('BufWinEnter', {
  group = group,
  callback = function(args)
    if ours(args.buf) then show_keys() end
  end,
})

vim.api.nvim_create_autocmd('BufWritePost', {
  group = group,
  callback = function(args)
    if not ours(args.buf) then return end
    -- Said first, because a save that counts hits under each choice of a setting takes seconds,
    -- and Neovim takes no keys until it is done.
    -- `unsilent`, because Enter on a box saves with `:silent`.
    vim.cmd [[unsilent echo 'Applying…']]
    vim.cmd.redraw()
    local result = vim.system({ python, script, 'save', vim.api.nvim_buf_get_name(args.buf) }, { text = true }):wait()
    local message = vim.trim(result.stdout or '')
    if result.code ~= 0 and result.code ~= 2 then message = vim.trim(result.stderr or '') end
    -- After the write has finished: a buffer cannot be read again from inside its own write.
    -- `:checktime` reads this file again and the others the save rewrote, and keeps the cursor.
    -- Not `:edit!`: it unloads the buffer first, which turns `:Render` off.
    vim.schedule(function()
      vim.cmd 'silent! checktime'
      vim.api.nvim_echo({ { message, result.code == 0 and 'MoreMsg' or 'WarningMsg' } }, true, {})
    end)
  end,
})

-- What lets `:checktime` read a rewritten file without asking.
vim.o.autoread = true

for _, buf in ipairs(vim.api.nvim_list_bufs()) do
  if vim.api.nvim_buf_is_loaded(buf) and ours(buf) then
    attach(buf)
    show_keys()
  end
end
