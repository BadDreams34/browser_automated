// select all elements from them filter those whose aria role is present and out of those categorise,all the internal a hrefs ? or wtv but just what?

// i think i should try it with a dsa approach 

// i dont know how to get all elements maybe 




// if element.aria_role present then 

// add it like aria-role name : something useful or initially,all, the information thus categorising elements based on aria-roles

const elements_with_role = document.querySelectorAll('[role]');
// returns an array of elements
const extra_semantic_roles = ['aria-required','aria-pressed','aria-placeholder','aria-haspopup','aria-disabled','aria-description','aria-expanded','aria-current','aria-checked'];

const nodes_with_aria_role = {}



elements_with_role.forEach((el)=> {
    const role = el.getAttribute('role').trim().toLowerCase();
    if (!nodes_with_aria_role[role]) {
        nodes_with_aria_role[role] = []
    }
    const elem = {   
        element : el,
        attributes : el.attributes,
        childs : el.children,
        class_name : el.className,
        id : el.id
    }
    
    
    extra_semantic_roles.forEach((sem_role)=> {
        if (el.hasAttribute(sem_role)) {
            elem[sem_role] = el.getAttribute(sem_role)
        }

    })

    nodes_with_aria_role[role].push(elem)

})

console.log(nodes_with_aria_role)