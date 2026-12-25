"""Stationery, books and toys leave the paper and household families.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-23

Puzzles sat next to the toilet paper and toy cars next to the bin bags. The types move to a
family of their own with the characteristics only they use; every id stays, so products, saved
lists and links keep pointing at the same rows. The closure is rebuilt by the seed, which runs
after the migrations. On an empty database there is nothing to move and the seed creates it all.
"""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

FAMILY = "papeleria_juguetes"

MOVED = {
    "papel_celulosa": [
        "baraja_de_cartas",
        "boligrafo",
        "ceras_de_colores",
        "cinta_correctora",
        "cuaderno",
        "escenario_de_juego",
        "globo_de_agua",
        "goma_de_borrar",
        "juego_de_mesa",
        "juguete_de_equilibrio",
        "juguete_de_manualidades",
        "juguete_musical",
        "lapices_de_colores",
        "lapiz_de_grafito",
        "libro_de_actividades_navideno",
        "libro_infantil",
        "libro_y_laminas_para_colorear",
        "muneca",
        "papel_de_impresora",
        "pizarra_infantil",
        "plastilina_y_masas",
        "puzle_2",
        "rotulador",
        "rotulador_permanente",
        "sobre",
    ],
    "menaje": [
        "coche_de_juguete",
        "colgante_de_peluche",
        "cuento_infantil",
        "dron_y_cuadricoptero",
        "electrodomestico_de_juguete",
        "figuras_de_juguete",
        "juego_de_clasificacion",
        "juego_de_mesa_educativo",
        "juego_de_motricidad",
        "juguete_antiestres",
        "juguete_de_construccion",
        "juguete_de_imitacion_de_cocina",
        "juguete_de_madera",
        "juguete_educativo_2",
        "juguete_electronico",
        "juguetes_montessori_y_sensoriales",
        "libro_de_actividades_infantil",
        "libro_infantil_interactivo",
        "marioneta",
        "mascota_de_juguete",
        "mesa_de_juego_infantil",
        "pelota_de_juguete",
        "peluche",
        "piscina_de_bolas",
        "sacapuntas",
        "set_de_juego",
    ],
}

CHARACTERISTICS = {
    "papel_celulosa": [
        "formato_venta",
        "variante_puzle",
        "tipo_libro_infantil",
        "contenido_kit",
        "tipo_manualidad",
    ],
    "menaje": ["tipo_juguete"],
}


def _move(bind: sa.Connection, source: str, target: str, moved: list[str], own: list[str]) -> None:
    keys = {"source": source, "target": target, "moved": moved, "own": own}
    # A name taken in the target family would break its uniqueness: that type stays put.
    bind.execute(
        sa.text(
            "update category c set parent_id = target.id from category source, category target "
            "where source.key = :source and target.key = :target and c.parent_id = source.id "
            "and c.key = any(:moved) and not exists (select 1 from category other "
            "  where other.parent_id = target.id and other.name = c.name)"
        ),
        keys,
    )
    bind.execute(
        sa.text(
            "update characteristic ch set family_category_id = target.id "
            "from category source, category target "
            "where source.key = :source and target.key = :target "
            "and ch.family_category_id = source.id and ch.key = any(:own)"
        ),
        keys,
    )


def upgrade() -> None:
    bind = op.get_bind()
    created = bind.execute(
        sa.text(
            "insert into category (key, name, parent_id, level, is_vague) "
            "select :key, 'Papelería, libros y juguetes', id, 2, true from category "
            "where key = 'limpieza_hogar' on conflict (key) do nothing returning id"
        ),
        {"key": FAMILY},
    ).first()
    if created is None:
        return
    for source, moved in MOVED.items():
        _move(bind, source, FAMILY, moved, CHARACTERISTICS[source])


def downgrade() -> None:
    bind = op.get_bind()
    for source, moved in MOVED.items():
        _move(bind, FAMILY, source, moved, CHARACTERISTICS[source])
    family = {"key": FAMILY}
    bind.execute(
        sa.text(
            "delete from category_closure where ancestor_id = (select id from category "
            "where key = :key) or descendant_id = (select id from category where key = :key)"
        ),
        family,
    )
    bind.execute(sa.text("delete from category where key = :key"), family)
