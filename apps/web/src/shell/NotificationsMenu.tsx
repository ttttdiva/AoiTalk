import { createEffect, omit, onSettled, Show } from 'solid-js';
import { Icon } from '../Icon';
import type { ScreenProps } from '../platform';
import { NotificationsContent } from '../features/notifications';
import { showDropdown } from './layers';
import styles from './shell.module.css';

type NotificationsMenuProps = ScreenProps & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

export function NotificationsMenu(props: NotificationsMenuProps) {
  const screenProps = omit(props, 'open', 'onOpenChange');
  let anchor!: HTMLButtonElement;
  let panel!: HTMLDialogElement;

  createEffect(() => props.open, visible => {
    if (!visible) return;
    const close = showDropdown(panel, anchor, 'right', {
      width: 'min(28rem,calc(100vw - 16px))',
      maxHeight: 'min(36rem,78dvh)',
      overflow: 'hidden',
    });
    onSettled(() => {
      if (panel.open) panel.querySelector<HTMLElement>('button, input')?.focus({ preventScroll: true });
    });
    return close;
  });

  function handleClose(restoreFocus?: boolean) {
    props.onOpenChange(false);
    if (restoreFocus) anchor.focus({ preventScroll: true });
  }

  return (
    <>
      <button
        ref={anchor}
        class={styles.railAction}
        type="button"
        aria-label="Alerts"
        title="Alerts"
        aria-expanded={props.open ? 'true' : 'false'}
        aria-haspopup="dialog"
        onClick={() => props.onOpenChange(!props.open)}
      >
        <Icon name="notifications" /><span>Alerts</span>
      </button>
      <dialog
        ref={panel}
        aria-label="通知"
        class={styles.notificationsPopup}
        onCancel={e => {
          e.preventDefault();
          props.onOpenChange(false);
        }}
      >
        <Show when={props.open}>
          <NotificationsContent
            {...screenProps}
            mode="popup"
            onClose={handleClose}
          />
        </Show>
      </dialog>
    </>
  );
}
