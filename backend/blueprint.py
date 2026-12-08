import datetime
import json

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


LAREAS_SRID = LAreas.query.first().geom.srid or 2154

ID_OBS_MODULE = TModules.query.filter(TModules.name == "observations").first()

DEFAULT_PROGRAM = current_app.config.get(
    "RESULTS_DEFAULT_PROGRAM",
    (
        ProgramsModel.query.filter(
            and_(ProgramsModel.is_active, ProgramsModel.module == ID_OBS_MODULE)
        ).first()
    ).id_program,
)

print(f"DEFAULT_PROGRAM {ID_OBS_MODULE} {DEFAULT_PROGRAM}")

DEFAULT_AREA_TYPE = current_app.config.get("RESULTS_DEFAULT_AREA_TYPE", "DEP_SIMP")

AREA_TYPE_ID = (
    BibAreasTypes.query.filter(BibAreasTypes.type_code == DEFAULT_AREA_TYPE).first()
).id_type


@blueprint.route("/", methods=["GET"])
def index():
    id_program = request.args.get("id_program")
    taxonomy_list: int = 100
    if id_program:
        taxonomy_list = (
            ProgramsModel.query.filter(
                ProgramsModel.id_program == id_program
            ).first()
        ).taxonomy_list
    return render_template(
        "index.html",
        api_taxhub=API_TAXHUB,
        default_program=DEFAULT_PROGRAM,
        area_type=AREA_TYPE_ID,
        taxonomy_list=taxonomy_list,
    )


@blueprint.route("/v2", methods=["GET"])
def v2():
    id_program = request.args.get("id_program")
    taxonomy_list: int = 100
    if id_program:
        taxonomy_list = (
            ProgramsModel.query.filter(
                ProgramsModel.id_program == id_program
            ).first()
        ).taxonomy_list
    return render_template(
        "v2.html",
        api_taxhub=API_TAXHUB,
        default_program=DEFAULT_PROGRAM,
        area_type=AREA_TYPE_ID,
        taxonomy_list=taxonomy_list,
    )



@blueprint.route("/area_types/list", methods=["GET"])
def get_area_types():
    return [item.as_dict() for item in BibAreasTypes.query.all()]


@blueprint.route("/areas/list", methods=["GET"])
@json_resp
def get_areas():
    id_type = request.args.get("id_type", default=AREA_TYPE_ID)
    query = LAreas.query.filter(LAreas.id_type == id_type)
    for item in query.all():
        print(dir(item))
    return {
        "type": "FeatureCollection",
        "features": [item.as_geofeature() for item in query.all()],
    }


@blueprint.route("/synthesis/map", methods=["GET"])
def get_map_synthesis():
    # obs_args = {key: args[key] for key in ["id_observation", "cd_nom"] if key in args}
    # validation_args = {
    #     key: args[key] for key in args.keys() if key.startswith("date") if key in args
    # }
    # obs_args = {**obs_args, **validation_args}

    start_year = int(request.args.get("start_year", default=datetime.date.today().year - 20))
    cd_nom = request.args.get("cd_nom")
    # is_valid = request.args.get("is_valid", default=AREA_TYPE_ID)
    id_program = request.args.get("id_program")
    id_area = request.args.get("id_area")
    id_type = request.args.get("id_type", default=AREA_TYPE_ID)

    # last_n_years=
    query = (
        LAreas.query.filter(LAreas.id_type == id_type)
        .outerjoin(
            ObservationModel,
            LAreas.geom.st_intersects(
                func.ST_Transform(ObservationModel.geom, LAREAS_SRID)
            ),
        )
        .outerjoin(Taxref, ObservationModel.cd_nom == Taxref.cd_nom)
        # .filter(LAreas.enable)
    )

    if id_program:
        query = query.filter(ObservationModel.id_program == id_program)
    if id_area:
        query = query.filter(LAreas.id_area == id_area)
    if cd_nom:
        query = query.filter(ObservationModel.cd_nom == cd_nom)

    query = (
        query.filter(func.extract("year", ObservationModel.date) >= start_year)
        .group_by(LAreas.id_area)
        .values(
            LAreas.id_area,
            LAreas.area_name,
            LAreas.area_code,
            func.count(distinct(ObservationModel.cd_nom)).label("count_taxa"),
            func.count(ObservationModel.id_observation).label("count_occtax"),
            func.round(func.avg(ObservationModel.count),2).label("avg_count"),
            func.st_asgeojson(func.st_transform(LAreas.geom, 4326)).label("geometry"),
        )
    )

    geojson_features = []
    for item in query:
        dict_item = item._asdict()
        geometry = json.loads(dict_item.pop("geometry"))
        id_area = dict_item.pop("id_area")
        feature = Feature(geometry=geometry, properties=dict_item, id=id_area)
        geojson_features.append(feature)
    return jsonify(FeatureCollection(geojson_features))


@blueprint.route("/synthesis/chart/obs_by_year", methods=["GET"])
def get_chart_synthesis():
    start_year = int(request.args.get("start_year", default=datetime.date.today().year - 20))
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")

    delta = ObservationModel.query.filter(
        func.extract("year", ObservationModel.date) >= start_year
    ).values(
        func.min(func.extract("year", ObservationModel.date)).label("min"),
        func.max(func.extract("year", ObservationModel.date)).label("max"),
    )

    for d in delta:
        data = d
        break
    date_list = func.generate_series(data.min, data.max).alias("label")
    label = column("label")
    query = (
        db.session.query(
            label,
            func.count(distinct(ObservationModel.cd_nom)).label("count_taxa"),
            func.count(ObservationModel.id_observation).label("count_occtax"),
        )
        .select_from(date_list)
        .outerjoin(
            ObservationModel,
            label == func.extract("year", ObservationModel.date),
        )
        .filter(func.extract("year", ObservationModel.date) >= start_year)
        .group_by(label)
        .order_by(label)
    )

    if id_program:
        query = query.filter(ObservationModel.id_program == id_program)
    if cd_nom:
        query = query.filter(ObservationModel.cd_nom == cd_nom)
    return jsonify([item._asdict() for item in query.all()])



@blueprint.route("/synthesis/chart/classified_areas", methods=["GET"])
def get_chart_synthesis_classified_areas():
    start_year = int(request.args.get("start_year", default=datetime.date.today().year - 20))
    cd_nom = request.args.get("cd_nom")
    id_program = request.args.get("id_program")
    id_type = request.args.get("id_type", default=AREA_TYPE_ID)
    n = int(request.args.get("n", default=10))

    query = (
        db.session.query(
            LAreas.area_name.label("label"),
            func.max(ObservationModel.count).label("max_count"),
        )
        .select_from(LAreas)
        .filter(LAreas.id_type == id_type)
        .outerjoin(
            ObservationModel,
            LAreas.geom.st_intersects(
                func.ST_Transform(ObservationModel.geom, LAREAS_SRID)
            ),
        )
        .filter(func.extract("year", ObservationModel.date) >= start_year)
        .group_by(LAreas.id_area, LAreas.area_name)
    )

    if id_program:
        query = query.filter(ObservationModel.id_program == id_program)
    if cd_nom:
        query = query.filter(ObservationModel.cd_nom == cd_nom)

    query = query.order_by(func.max(ObservationModel.count).desc()).limit(n)
    return jsonify([item._asdict() for item in query.all()])

@blueprint.route("/synthesis/list", methods=["GET"])
def getList():
    start_year = int(request.args.get("start_year", default=datetime.date.today().year - 20))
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

    if id_program:
        query = query.filter(ObservationModel.id_program == id_program)
    if cd_nom:
        query = query.filter(ObservationModel.cd_nom == cd_nom)

    return jsonify([row._asdict() for row in query.all()])
