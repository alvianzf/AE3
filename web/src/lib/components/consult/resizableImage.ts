// Extends @tiptap/extension-image with `width` and `align` attributes
// (persisted as inline styles, so they survive a save/reload round-trip
// through plain HTML and PDF export) and a NodeView that adds click-to-select
// and a bottom-right drag handle.
import TiptapImage from '@tiptap/extension-image';

function applyAlignment(el: HTMLElement, align: string | null | undefined) {
	if (align === 'center') {
		el.style.display = 'block';
		el.style.marginLeft = 'auto';
		el.style.marginRight = 'auto';
	} else if (align === 'right') {
		el.style.display = 'block';
		el.style.marginLeft = 'auto';
		el.style.marginRight = '0';
	} else {
		el.style.display = 'inline-block';
		el.style.marginLeft = '';
		el.style.marginRight = '';
	}
}

export const ResizableImage = TiptapImage.extend({
	addAttributes() {
		return {
			...this.parent?.(),
			width: {
				default: null,
				parseHTML: (element) => element.style.width || element.getAttribute('width'),
				renderHTML: () => ({})
			},
			align: {
				default: 'left',
				parseHTML: (element) => {
					const ml = element.style.marginLeft;
					const mr = element.style.marginRight;
					if (ml === 'auto' && mr === 'auto') return 'center';
					if (ml === 'auto') return 'right';
					return 'left';
				},
				renderHTML: () => ({})
			}
		};
	},

	renderHTML({ HTMLAttributes }) {
		const { width, align, ...rest } = HTMLAttributes;
		const styles: string[] = [];
		if (width) styles.push(`width: ${width}`);
		if (align === 'center') {
			styles.push('display: block', 'margin-left: auto', 'margin-right: auto');
		} else if (align === 'right') {
			styles.push('display: block', 'margin-left: auto', 'margin-right: 0');
		}
		if (styles.length) rest.style = styles.join('; ');
		return ['img', rest];
	},

	addNodeView() {
		return ({ node, editor, getPos }) => {
			const container = document.createElement('span');
			container.className = 'resizable-image';
			container.style.position = 'relative';
			container.style.maxWidth = '100%';
			if (node.attrs.width) container.style.width = node.attrs.width;
			applyAlignment(container, node.attrs.align);

			const img = document.createElement('img');
			img.src = node.attrs.src;
			if (node.attrs.alt) img.alt = node.attrs.alt;
			img.style.display = 'block';
			img.style.width = '100%';
			img.style.height = 'auto';
			img.style.borderRadius = 'inherit';
			img.style.cursor = 'pointer';
			container.appendChild(img);

			img.addEventListener('click', (e) => {
				e.preventDefault();
				const pos = typeof getPos === 'function' ? getPos() : undefined;
				if (typeof pos === 'number') {
					editor.chain().focus().setNodeSelection(pos).run();
				}
			});

			const handle = document.createElement('span');
			handle.className = 'resize-handle';
			handle.setAttribute('aria-hidden', 'true');
			container.appendChild(handle);

			let startX = 0;
			let startWidth = 0;
			const onPointerMove = (e: PointerEvent) => {
				const delta = e.clientX - startX;
				const parentWidth = container.parentElement?.clientWidth || startWidth;
				const next = Math.max(60, Math.min(parentWidth, startWidth + delta));
				container.style.width = `${next}px`;
			};
			const onPointerUp = () => {
				document.removeEventListener('pointermove', onPointerMove);
				document.removeEventListener('pointerup', onPointerUp);
				const pos = typeof getPos === 'function' ? getPos() : undefined;
				if (typeof pos === 'number') {
					editor
						.chain()
						.setNodeSelection(pos)
						.updateAttributes('image', { width: container.style.width })
						.run();
				}
			};
			handle.addEventListener('pointerdown', (e) => {
				e.preventDefault();
				startX = e.clientX;
				startWidth = container.getBoundingClientRect().width;
				document.addEventListener('pointermove', onPointerMove);
				document.addEventListener('pointerup', onPointerUp);
			});

			return {
				dom: container,
				update(updatedNode) {
					if (updatedNode.type.name !== 'image') return false;
					img.src = updatedNode.attrs.src;
					container.style.width = updatedNode.attrs.width || '';
					applyAlignment(container, updatedNode.attrs.align);
					return true;
				}
			};
		};
	}
});
