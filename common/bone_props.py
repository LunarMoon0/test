import bpy
from bpy.types import Armature
from mathutils import Matrix, Vector

def get_edit_matrix(armature: bpy.types.Armature, bone_name: str) -> Matrix:
    """
    Get the edit / rest bone matrix.
    """
    if armature is not None:
        bpy.context.view_layer.objects.active = armature
        bpy.ops.object.mode_set(mode='EDIT')

    bone = armature.data.edit_bones[bone_name]
    mat_parent = Matrix(bone.parent.get('matrix')) if bone.parent else Matrix.Identity(4)
    mat = Matrix(bone.get('matrix'))

    return (mat_parent.inverted() @ mat)


def get_edit_matrix_2(armature: bpy.types.Armature, bone_name: str) -> Matrix:
    """
    Get the edit / rest bone matrix.
    """
    bone = armature.data.edit_bones[bone_name]
    mat_parent = Matrix(bone.parent.get('matrix')) if bone.parent else Matrix.Identity(4)
    mat = (mat_parent.inverted() @ Matrix(bone.get('matrix')))

    return mat
