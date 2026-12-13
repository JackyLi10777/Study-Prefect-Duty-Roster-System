"""A local menu-search dialog. Its caller owns grants and guarded navigation."""
from nicegui.element import Element


class FeatureSearch(Element, component='feature_search.js'):
    def __init__(self, labels):
        super().__init__()
        self._props['labels'] = labels
