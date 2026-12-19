"""Build a run-local binding; never grant authority to prompt content."""

from .loader import SkillLoader
from .models import SkillBinding, SkillBlock, SkillOptions, SkillSession
from .policy import resolve
from .registry import SkillRegistry
from .selector import select


class SkillManager:
    def __init__(
        self, options=None, *, max_chars=2400, operator_limit=None, enabled=True, loader=None
    ):
        self.expected_binding = None
        self.options = options or SkillOptions()
        self.max_chars = max_chars
        self.operator_limit = operator_limit
        self.enabled = enabled
        self.loader = loader

    @classmethod
    def from_settings(cls, settings):
        manager = cls(
            SkillOptions(mode=settings.skill_mode, name=settings.skill_name),
            max_chars=settings.skill_max_chars,
            enabled=settings.skills_enabled,
            operator_limit=settings.skill_operator_tools,
        )

        manager.expected_binding = settings._expected_binding
        return manager

    def prepare(self, task, available, *, restore=None):
        options = restore.binding.options if restore else self.options
        catalog = None
        document = None
        if options.mode != "off":
            if not self.enabled:
                raise ValueError("Skills disabled by host")
            loader = self.loader or SkillLoader()
            catalog = SkillRegistry(loader.discover(), available)
        selection = restore.binding.selection if restore else select(task, options, catalog)
        if (options.mode == "off" and selection.name is not None) or (
            options.mode == "manual" and options.name != selection.name
        ):
            raise ValueError("Inconsistent skill selection")
        if selection.name:
            document = loader.load(catalog.get(selection.name))
        meta = document.meta if document else None
        binding = SkillBinding(
            options=options,
            selection=selection,
            content_sha256=document.digest if document else None,
            version=meta.version if meta else None,
            catalog_sha256=catalog.digest if catalog else None,
            effective_tools=resolve(meta, available, self.operator_limit),
            max_chars=self.max_chars,
        )
        if (
            not restore
            and self.expected_binding
            and self.expected_binding != binding.binding_sha256
        ):
            raise ValueError("skill_binding_changed")
        if restore:
            if not (
                restore.binding_sha256 == restore.binding.binding_sha256 == binding.binding_sha256
            ):
                raise ValueError("Skill binding changed; resume refused")
            binding = restore.binding
        return SkillSession(binding, document)

    @staticmethod
    def render(session, phase, repair_required, remaining):
        if not session.document or phase in ("completed", "failed"):
            return SkillBlock("", False)
        sections = dict(session.document.sections)
        key = "repair" if repair_required and "repair" in sections else phase
        current = sections.get(key, "")
        common = sections["common"]
        full = "\n".join(filter(None, (common, current)))
        for instruction in (full, current, common):
            text = f"Skill guidance ({session.document.meta.name})\n{instruction}"
            if instruction and len(text) <= min(remaining, session.binding.max_chars):
                return SkillBlock(text, instruction != full)
        return SkillBlock("", True)
