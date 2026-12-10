import datetime
import json
from functools import lru_cache

from flask import Blueprint, current_app, jsonify, render_template, request
from geojson import Feature, FeatureCollection
from gncitizen.core.commons.models import ProgramsModel, TModules
from gncitizen.core.observations.models import ObservationModel
from gncitizen.core.taxonomy.models import Taxref
from gncitizen.utils.env import API_TAXHUB
from server import db
from sqlalchemy.sql.expression import and_, column, distinct, func
from utils_flask_sqla.response import json_resp

from .ref_geo.models import BibAreasTypes, LAreas

blueprint = Blueprint("results_url", __name__, template_folder="templates")

DEFAULT_TAXONOMY_LIST = 100
DEFAULT_AREA_TYPE_CODE = "DEP_SIMP"
DEFAULT_SRID = 2154


def _get_int_arg(name: str, default: int) -> int:
    """Lit un paramètre entier de la query string, avec valeur par défaut."""
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=1)
def _lareas_srid() -> int:
    area = LAreas.query.first()
    return area.geom.srid if area is not None else DEFAULT_SRID


@lru_cache(maxsize=1)
def _default_area_type_id() -> int:
    type_code = current_app.config.get("RESULTS_DEFAULT_AREA_TYPE", DEFAULT_AREA_TYPE_CODE)
    area_type = (
        BibAreasTypes.query.filter(BibAreasTypes.type_code == type_code).first()
    )
    if area_type is None:
        raise RuntimeError(f"Type d'aire introuvable pour le code '{type_code}'")
    return area_type.id_type


@lru_cache(maxsize=1)
def _default_program() -> int:
    id_program = current_app.config.get("RESULTS_DEFAULT_PROGRAM")
    if id_program is not None:
        return id_program
    module = TModules.query.filter(TModules.name == "observations").first()
    program = (
        ProgramsModel.query.filter(
            and_(ProgramsModel.is_active, ProgramsModel.module == module)
        ).first()
        if module is not None
        else None
    )
    if program is None:
        raise RuntimeError(
            "Aucun programme actif trouvé pour le module 'observations'"
        )
    return program.id_program


def _taxonomy_list_for(id_program: str | None) -> int:
    if not id_program:
        return DEFAULT_TAXONOMY_LIST
    program = (
        ProgramsModel.query.filter(ProgramsModel.id_program == id_program).first()
    )
    return program.taxonomy_list if program is not None else DEFAULT_TAXONOMY_LIST


def _apply_observation_filters(query, id_program=None, cd_nom=None):
    """Applique les filtres communs sur les observations."""
    if id_program:
        query = query.filter(ObservationModel.id_program == id_program)
    if cd_nom:
        query = query.filter(ObservationModel.cd_nom == cd_nom)
    return query


def _render(template: str):
    return render_template(
        template,
        api_taxhub=API_TAXHUB,
        default_program=_default_program(),
        area_type=_default_area_type_id(),
        taxonomy_list=_taxonomy_list_for(request.args.get("id_program")),
    )


@blueprint.route("/", methods=["GET"])
def index():
    return _render("index.html")


@blueprint.route("/v2", methods=["GET"])
def v2():
    return _render("v2.html")


@blueprint.route("/area_types/list", methods=["GET"])
@json_resp
def get_area_types():
    return [item.as_dict() for item in BibAreasTypes.query.all()]


@blueprint.route("/areas/list", methods=["GET"])
@json_resp
def get_areas():
    id_type = _get_int_arg("id_type", _default_area_type_id())
    areas = LAreas.query.filter(LAreas.id_type == id_type).all()
    return {
        "type": "FeatureCollection",
        "features": [item.as_geofeature() for item in areas],
    }


@blueprint.route("/synthesis/map", methods=["GET"])
def get_map_synthesis():
    start_year = _get_int_arg(
        "start_year", datetime.date.today().year - 20
    )
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")
    id_area = request.args.get("id_area")
    id_type = _get_int_arg("id_type", _default_area_type_id())

    # Le filtre sur l'année étant appliqué systématiquement, la jointure
    # est traitée comme une jointure interne : seules les zones ayant des
    # observations sur la période apparaissent dans la synthèse.
    query = (
        LAreas.query.filter(LAreas.id_type == id_type)
        .join(
            ObservationModel,
            and_(
                LAreas.geom.st_intersects(
                    func.ST_Transform(ObservationModel.geom, _lareas_srid())
                ),
                func.extract("year", ObservationModel.date) >= start_year,
            ),
        )
    )

    if id_area:
        query = query.filter(LAreas.id_area == id_area)

    query = _apply_observation_filters(query, id_program=id_program, cd_nom=cd_nom)

    query = query.group_by(LAreas.id_area).values(
        LAreas.id_area,
        LAreas.area_name,
        LAreas.area_code,
        func.count(distinct(ObservationModel.cd_nom)).label("count_taxa"),
        func.count(ObservationModel.id_observation).label("count_occtax"),
        func.round(func.avg(ObservationModel.count), 2).label("avg_count"),
        func.st_asgeojson(func.st_transform(LAreas.geom, 4326)).label("geometry"),
    )

    geojson_features = []
    for item in query:
        dict_item = item._asdict()
        geometry = json.loads(dict_item.pop("geometry"))
        feature_id = dict_item.pop("id_area")
        feature = Feature(geometry=geometry, properties=dict_item, id=feature_id)
        geojson_features.append(feature)
    return jsonify(FeatureCollection(geojson_features))


@blueprint.route("/synthesis/chart/obs_by_year", methods=["GET"])
def get_chart_synthesis():
    start_year = _get_int_arg(
        "start_year", datetime.date.today().year - 20
    )
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")

    delta = (
        db.session.query(
            func.min(func.extract("year", ObservationModel.date)).label("min"),
            func.max(func.extract("year", ObservationModel.date)).label("max"),
        )
        .filter(func.extract("year", ObservationModel.date) >= start_year)
        .first()
    )
    if delta is None or delta.min is None or delta.max is None:
        return jsonify([])

    date_list = func.generate_series(delta.min, delta.max).alias("label")
    label = column("label")
    query = (
        db.session.query(
            label,
            func.count(distinct(ObservationModel.cd_nom)).label("count_taxa"),
            func.count(ObservationModel.id_observation).label("count_occtax"),
        )
        .select_from(date_list)
        .join(
            ObservationModel,
            label == func.extract("year", ObservationModel.date),
        )
        .group_by(label)
        .order_by(label)
    )

    query = _apply_observation_filters(query, id_program=id_program, cd_nom=cd_nom)
    return jsonify([item._asdict() for item in query.all()])


@blueprint.route("/synthesis/chart/classified_areas", methods=["GET"])
def get_chart_synthesis_classified_areas():
    start_year = _get_int_arg(
        "start_year", datetime.date.today().year - 20
    )
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")
    id_type = _get_int_arg("id_type", _default_area_type_id())
    n = _get_int_arg("n", 10)

    ranked = (
        db.session.query(
            LAreas.id_area.label("id_area"),
            LAreas.area_name.label("area_name"),
            ObservationModel.count.label("obs_count"),
            ObservationModel.date.label("obs_date"),
            func.row_number()
            .over(
                partition_by=LAreas.id_area,
                order_by=(
                    ObservationModel.count.desc(),
                    ObservationModel.date.desc(),
                ),
            )
            .label("rn"),
        )
        .select_from(LAreas)
        .filter(LAreas.id_type == id_type)
        .join(
            ObservationModel,
            and_(
                LAreas.geom.st_intersects(
                    func.ST_Transform(ObservationModel.geom, _lareas_srid())
                ),
                func.extract("year", ObservationModel.date) >= start_year,
            ),
        )
    )

    ranked = _apply_observation_filters(ranked, id_program=id_program, cd_nom=cd_nom)
    ranked = ranked.subquery()

    query = (
        db.session.query(
            ranked.c.area_name.label("label"),
            ranked.c.obs_count.label("max_count"),
            ranked.c.obs_date.label("max_date"),
        )
        .filter(ranked.c.rn == 1)
        .order_by(ranked.c.obs_count.desc())
        .limit(n)
    )
    return jsonify([item._asdict() for item in query.all()])


@blueprint.route("/synthesis/list", methods=["GET"])
def get_synthesis_list():
    start_year = _get_int_arg(
        "start_year", datetime.date.today().year - 20
    )
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")

    query = (
        db.session.query(
            ObservationModel.cd_nom,
            Taxref.lb_nom,
            Taxref.nom_vern,
            func.count(ObservationModel.id_observation).label("count_occtax"),
            func.max(ObservationModel.date).label("last_data"),
        )
        .filter(func.extract("year", ObservationModel.date) >= start_year)
        .join(Taxref, Taxref.cd_nom == ObservationModel.cd_nom)
        .group_by(ObservationModel.cd_nom, Taxref.lb_nom, Taxref.nom_vern)
        .order_by(func.count(ObservationModel.id_observation).desc())
    )

    query = _apply_observation_filters(query, id_program=id_program, cd_nom=cd_nom)
    return jsonify([row._asdict() for row in query.all()])
