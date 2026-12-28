"""{% dialog %}: a button and the dialog it opens (ADR-093). The rules are in docs/modal-guidelines.md; the behaviour is in
desk/static/desk/dialogs.js."""
from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()
FOOTER = '<div class="form-footer">'
CANCEL = '<button type="button" class="secondary" data-dialog-close>취소</button>'


@register.simple_block_tag
def dialog(content, ident, label, title='', style='secondary', size='', button=True, open=False, key=''):
    """`button=False` draws only the dialog (its buttons stand elsewhere with data-dialog-open). `open=True` is for a page that
    is about one entry of a list: the dialog is open when the page itself is visited. `key` tells the dialogs of a repeated row
    apart: the id becomes ident-key."""
    ident = f'{ident}-{key}' if key else ident
    body = str(content)
    if 'data-dialog-close' in body:
        pass
    elif FOOTER in body:
        body = body.replace(FOOTER, '<div class="form-footer dialog-buttons">' + CANCEL)
    else:  # nothing to send, only to read
        body += '<div class="dialog-buttons">' + CANCEL.replace('취소', '닫기') + '</div>'
    # The body is what the template between the tags drew, so its values are escaped already; the replacements add constants.
    drawn = mark_safe(body)  # nosec B308 B703
    opener = format_html('<button type="button" class="{}" data-dialog-open="{}" aria-haspopup="dialog">{}</button>',
                         style, ident, label) if button else ''
    return format_html('{}<dialog class="record-dialog{}" id="{}" aria-labelledby="{}-title"{}>'
                       '<h2 class="dialog-title" id="{}-title">{}</h2>{}</dialog>',
                       opener, f' {size}' if size else '', ident, ident, format_html(' data-dialog-auto{}', '') if open else '',
                       ident, title or label, drawn)


@register.simple_block_tag
def entry_dialog(content, ident, entry, name, noun, new_url, size='', open=False, verb='등록'):
    """The form of a list page that serves both a new entry and the entry the address names. The list links to an entry with
    data-dialog-page=ident; the same address opened by itself shows the list with this dialog open."""
    if entry:
        return format_html('<a class="button primary" href="{}" data-dialog-page="{}-new" aria-haspopup="dialog">{} {}</a>{}',
                           new_url, ident, noun, verb,
                           dialog(content, ident, '', title=f'{noun} 수정 · {name}', size=size, button=False, open=True))
    content = str(content).replace('>저장</button>', '>등록</button>')  # a new entry is registered, a changed one saved
    return dialog(content, f'{ident}-new', f'{noun} {verb}', style='primary', size=size, open=open)
