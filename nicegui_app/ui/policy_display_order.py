"""Stage roster row order without remounting the underlying settings inputs."""
from nicegui import ui

from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.components import dialog


def open_display_order(values, order, *, apply, return_focus_id):
    from nicegui_app.ui.policy_settings import L

    pending = list(order)
    with dialog(title=L('排列更表服務', 'Arrange roster services'),
                description=L('由上至下排列；同一服務的當值人員會放在一起。只改顯示次序，不改排班優先次序。',
                              'Order from top to bottom; each service stays together. This changes display order, not scheduling priority.'),
                presentation='sheet', test_id='policy-order-dialog') as modal:
        listing = ui.column().classes('w-full gap-1').props('role=list data-testid=policy-order-list')
        entries = {}
        status = ui.label().classes('text-sm').props('role=status aria-live=polite')

        def move(identity, offset):
            index = pending.index(identity)
            destination = index + offset
            if not 0 <= destination < len(pending):
                return
            pending[index], pending[destination] = pending[destination], pending[index]
            entries[identity]['row'].move(target_index=destination)
            for position, key in enumerate(pending):
                entry = entries[key]
                entry['number'].set_text(str(position + 1))
                entry['up'].set_enabled(position > 0)
                entry['down'].set_enabled(position < len(pending) - 1)
            status.set_text(L(f"{entries[identity]['name']}：第 {destination + 1} 項", f"{entries[identity]['name']}: position {destination + 1}"))
            apply_button.set_enabled(pending != list(order))
            # At an edge, focus the remaining move action instead of losing focus.
            control = entries[identity]['up' if offset < 0 and destination > 0 or destination == len(pending)-1 else 'down']
            ui.run_javascript(f"document.getElementById('c{control.id}')?.focus();")

        with listing:
            for index, identity in enumerate(pending):
                name = business_label(identity, values[identity].get('display_name'), values[identity].get('display_name_zh'))
                with ui.element('div').classes('w-full items-center gap-2').style(
                        'display:grid;grid-template-columns:2ch minmax(0,1fr) 44px 44px;padding:4px 0;'
                        'border-bottom:1px solid var(--sy-border,#ddd)').props(f'role=listitem data-testid=policy-order-item-{identity}') as row:
                    number = ui.label(str(index + 1)).style('font-variant-numeric:tabular-nums')
                    ui.label(name).classes('break-words').style('min-width:0')
                    up = ui.button(icon='arrow_upward', on_click=lambda key=identity: move(key, -1)).props('flat')
                    up.props.update({'aria-label': L(f'上移 {name}', f'Move {name} up'), 'data-testid': f'policy-order-up-{identity}'})
                    down = ui.button(icon='arrow_downward', on_click=lambda key=identity: move(key, 1)).props('flat')
                    down.props.update({'aria-label': L(f'下移 {name}', f'Move {name} down'), 'data-testid': f'policy-order-down-{identity}'})
                    for button in (up, down):
                        button.style('width:44px;height:44px;min-width:44px;padding:0')
                    up.set_enabled(index > 0)
                    down.set_enabled(index < len(pending)-1)
                entries[identity] = dict(row=row, number=number, up=up, down=down, name=name)

        def accept():
            apply(tuple(pending))
            modal.close()

        with ui.row().classes('w-full gap-2 flex-wrap'):
            apply_button = ui.button(L('套用次序', 'Apply order'), on_click=accept).props('data-testid=policy-order-apply')
            apply_button.disable()
            ui.button(L('取消', 'Cancel'), on_click=modal.close).props('flat data-testid=policy-order-cancel')

    def closed():
        ui.run_javascript(f"document.getElementById('c{return_focus_id}')?.focus();")
        modal.delete()
    modal.on('hide', closed)
    modal.open()
