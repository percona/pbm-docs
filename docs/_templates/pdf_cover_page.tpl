<!--<h1>'{{ config.site_name }}'</h1>-->
{{ config.extra.added_key }}
{% set vars = config.plugins['macros'].variables %}
{% set release = vars.release %}
{% set key = release.replace('.', '_') %}
{% set release_date = vars.date.get(key, vars.date.get(key.replace('_', '') | int)) %}
<p>
<img src="_images/Percona_Color_Dark.svg" alt="Percona logo" />
</p>
<h1>Backup for MongoDB {{ release }}</h1>
{% if config.site_description %}
<h1>{{ config.site_description }}</h1>
{% endif %} 
<h2>{{ release }} ({{ release_date.strftime('%B %d, %Y') if release_date.strftime is defined else release_date }})</h2>
