"""Keep supplementary Chinese names searchable in embedded TrueType PDFs."""
from reportlab.pdfbase.ttfonts import TTFont


class UnicodeTTFont(TTFont):
    def addObjects(self, doc):
        # ReportLab 4.4.10 writes a scalar such as <20BB7> to ToUnicode.
        # PDF requires the UTF-16BE surrogate pair <D842DFB7>. The embedded
        # glyph and widths are already correct; only its text mapping changes.
        # Scope the correction to this font/document, without a global patch.
        state = self.state.get(doc)
        corrections = []
        if state is not None:
            for index, subset in enumerate(state.subsets):
                supplementary = [(code, char) for code, char in enumerate(subset) if char > 0xFFFF]
                if supplementary:
                    corrections.append((self.getSubsetInternalName(index, doc)[1:], supplementary))
        super().addObjects(doc)
        for name, supplementary in corrections:
            font = doc.idToObject['BasicFonts'].dict[name]
            stream = doc.idToObject[font.ToUnicode.name]
            for code, char in supplementary:
                stream.content = stream.content.replace(
                    f'<{code:02X}> <{char:04X}>',
                    f'<{code:02X}> <{chr(char).encode("utf-16-be").hex().upper()}>')
