"""The zone of each chain the catalog shows its prices in."""

#: The zone of each chain's active stores in León; ties keep the lowest zone id.
_CHAIN_ZONE = """
with store_zone as (
    select s.chain_id, s.zone_id, count(*) as stores
    from store s
    where s.is_active
    group by s.chain_id, s.zone_id
),
chosen as materialized (
    select distinct on (chain_id) chain_id, zone_id
    from store_zone
    order by chain_id, stores desc, zone_id
)
"""
