<!--<h1>'{{ config.site_name }}'</h1>-->
{{ config.extra.added_key }}
<p>
<img src="_images/Percona_Color_Dark.svg" alt="Percona logo" />
</p>
{% set release_vars = config.plugins['macros'].variables %}
{# YAML loads unquoted date keys such as 2_17_1 as integers. #}
{% set release_date = release_vars.date[release_vars.release | replace('.', '') | int] %}
<h1>{{ release_vars.pbm.full_name }} {{ release_vars.release }}</h1>
{% if config.site_description %}
<h1>{{ config.site_description }}</h1>
{% endif %} 
<h2>{{ release_vars.release }} ({{ release_date.strftime('%B %d, %Y') }})</h2>
