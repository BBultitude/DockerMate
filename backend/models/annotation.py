"""
Annotation model: our own notes about Docker things, keyed by *name*.

Docker is the source of truth for what exists (containers, networks, volumes,
images). This table only holds what Docker cannot store because labels are
immutable after creation: a resource's environment tag, whether it is adopted
as managed, a network's purpose, an image's update status.

Keyed by name (not ID) so recreating a container keeps its notes. A note for
something that no longer exists is harmless and is cleaned up on delete.
"""

from sqlalchemy import Column, Integer, String, Text, UniqueConstraint

from backend.models.database import Base


class Annotation(Base):
    __tablename__ = 'annotations'

    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)    # container | network | volume | image
    name = Column(String(255), nullable=False)
    key = Column(String(50), nullable=False)     # e.g. 'managed', 'environment', 'purpose'
    value = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint('kind', 'name', 'key', name='uq_annotation'),
    )

    def __repr__(self):
        return f"<Annotation {self.kind}/{self.name} {self.key}={self.value!r}>"
